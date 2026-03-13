"""
PubMed ETL
- Harvests recent publications by faculty list (CSV)
- Exact author matching via Full Author Name
- Optional affiliation scoping
- Can export JSON or load to arcc.db

Example:
    python pubmed.py --csv ../data/raw_data/faculty.csv --affiliation Yale -o pubmed.json
    python pubmed.py --csv ../data/raw_data/faculty.csv --persist --db arcc.db
"""

import argparse
import csv
import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
import xml.dom.minidom as minidom
from dotenv import load_dotenv
from tqdm import tqdm

from pubmed_helper import (
    connect_db, upsert_person, upsert_pub_and_link,
    validate_author_in_publication, check_duplicate_pmid,
    upsert_collaborations_for_pub,
)

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

# Load env for NCBI credentials
_load_dotenv_path = Path(__file__).parent.parent / "config" / ".env"
load_dotenv(_load_dotenv_path)
NCBI_API_KEY = os.getenv("NCBI_API_KEY")
NCBI_EMAIL = os.getenv("NCBI_EMAIL")


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def _params(base: Dict[str, Any]) -> Dict[str, Any]:
    if NCBI_API_KEY:
        base["api_key"] = NCBI_API_KEY
    if NCBI_EMAIL:
        base["email"] = NCBI_EMAIL
    return base


def _text(node_list) -> str:
    return (
        node_list[0].firstChild.nodeValue.strip()
        if node_list and node_list[0].firstChild
        else ""
    )


def _authors(article_node) -> List[Dict[str, Any]]:
    out = []
    for a in article_node.getElementsByTagName("Author"):
        last = _text(a.getElementsByTagName("LastName"))
        fore = _text(a.getElementsByTagName("ForeName"))
        init = _text(a.getElementsByTagName("Initials"))
        affn = a.getElementsByTagName("Affiliation")
        aff = _text(affn) if affn else ""
        out.append({"last": last, "fore": fore, "initials": init, "affiliation": aff})
    return out


def _abstract(article_node) -> str:
    abs_nodes = article_node.getElementsByTagName("Abstract")
    if not abs_nodes:
        return ""
    parts = []
    for t in abs_nodes[0].getElementsByTagName("AbstractText"):
        label = t.getAttribute("Label")
        txt = "".join(n.data for n in t.childNodes if n.nodeType == n.TEXT_NODE).strip()
        parts.append(f"{label}: {txt}" if label else txt)
    return "\n".join([p for p in parts if p])


def _keywords(medline_node) -> List[str]:
    kws = []
    for kw in medline_node.getElementsByTagName("Keyword"):
        val = "".join(n.data for n in kw.childNodes if n.nodeType == n.TEXT_NODE).strip()
        if val:
            kws.append(val)
    for mh in medline_node.getElementsByTagName("MeshHeading"):
        desc = mh.getElementsByTagName("DescriptorName")
        if desc:
            val = _text(desc)
            if val:
                kws.append(val)
    seen, out = set(), []
    for k in kws:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _grants(medline_node) -> List[Dict[str, str]]:
    out = []
    gl = medline_node.getElementsByTagName("GrantList")
    if not gl:
        return out
    for g in gl[0].getElementsByTagName("Grant"):
        grant_id = _text(g.getElementsByTagName("GrantID"))
        agency = _text(g.getElementsByTagName("Agency"))
        acronym = _text(g.getElementsByTagName("Acronym"))
        country = _text(g.getElementsByTagName("Country"))
        if grant_id or agency or acronym:
            out.append({"agency": agency or "", "acronym": acronym or "", "grant_id": grant_id or "", "country": country or ""})
    return out


def _esearch_pmids(query: str, retmax: int = 10) -> List[str]:
    """ESearch with publication-date sort; returns PMIDs (most recent first)."""
    params = _params({"db": "pubmed", "term": query, "retmode": "json", "retmax": retmax, "sort": "pub+date"})
    r = requests.get(f"{EUTILS}/esearch.fcgi", params=params, timeout=30)
    r.raise_for_status()
    return r.json().get("esearchresult", {}).get("idlist", [])


def _efetch_details(pmids: List[str], sleep_sec: float = 0.34) -> List[Dict[str, Any]]:
    """EFetch XML → structured dicts."""
    results = []
    if not pmids:
        return results
    for i in range(0, len(pmids), 200):
        batch = pmids[i : i + 200]
        params = _params({"db": "pubmed", "retmode": "xml", "id": ",".join(batch)})
        r = requests.get(f"{EUTILS}/efetch.fcgi", params=params, timeout=60)
        r.raise_for_status()
        doc = minidom.parseString(r.text)
        for pma in doc.getElementsByTagName("PubmedArticle"):
            medline = pma.getElementsByTagName("MedlineCitation")[0]
            art = medline.getElementsByTagName("Article")[0]
            pmid = _text(medline.getElementsByTagName("PMID"))
            title = _text(art.getElementsByTagName("ArticleTitle"))
            jtitle = ""
            jnode = art.getElementsByTagName("Journal")
            if jnode:
                jtitle = _text(jnode[0].getElementsByTagName("Title")) or _text(jnode[0].getElementsByTagName("ISOAbbreviation"))
            year = None
            if jnode:
                ji = jnode[0].getElementsByTagName("JournalIssue")
                if ji:
                    pd = ji[0].getElementsByTagName("PubDate")
                    if pd:
                        y_candidate = _text(pd[0].getElementsByTagName("Year")) or _text(pd[0].getElementsByTagName("MedlineDate"))
                        y4 = y_candidate[:4] if y_candidate else None
                        year = int(y4) if y4 and y4.isdigit() else None
            authors = _authors(art)
            abstr = _abstract(art)
            kw = _keywords(medline)
            grants = _grants(medline)
            results.append({
                "pmid": pmid,
                "title": title,
                "journal": jtitle,
                "year": year,
                "authors": authors,
                "abstract": abstr,
                "keywords": kw,
                "grants": grants,
            })
        time.sleep(sleep_sec)
    return results


def _normalize_name(full_name: str) -> Dict[str, str]:
    s = re.sub(r"\s+", " ", full_name.strip())
    parts = s.split(" ")
    first = parts[0]
    last = parts[-1]
    middle = " ".join(parts[1:-1]) if len(parts) > 2 else ""
    return {"first": first, "middle": middle, "last": last, "full": s}


def _build_author_query(full_name: str, affiliation: Optional[str]) -> str:
    q = f"{full_name}[Full Author Name]"
    if affiliation:
        q += f" AND {affiliation}[Affiliation]"
    return q


# -----------------------------------------------------------------------------
# fetch
# -----------------------------------------------------------------------------

def fetch(query: str, retmax: int = 10, sleep_sec: float = 0.34) -> List[Dict[str, Any]]:
    """Fetch publications for one author query (ESearch + EFetch)."""
    pmids = _esearch_pmids(query, retmax=retmax)
    records = _efetch_details(pmids, sleep_sec=sleep_sec)
    return records


# -----------------------------------------------------------------------------
# normalize
# -----------------------------------------------------------------------------

def normalize(record: Dict[str, Any]) -> Dict[str, Any]:
    """Add authors_json and ensure schema for DB persistence."""
    out = dict(record)
    out["authors_json"] = json.dumps(record.get("authors", []), ensure_ascii=False)
    return out


# -----------------------------------------------------------------------------
# run_search
# -----------------------------------------------------------------------------

def run_search(
    csv_path: str,
    affiliation: str = "",
    num_papers: int = 10,
    sleep: float = 0.34,
) -> Dict[str, Any]:
    """Run full search over faculty CSV, return payload."""
    faculty_rows = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("full_name"):
                faculty_rows.append(row)

    data_blocks = []
    for row in tqdm(faculty_rows, desc="Faculty"):
        full_name = row["full_name"].strip()
        aff = (row.get("affiliation") or affiliation or "").strip() or None
        query = _build_author_query(full_name, aff)
        try:
            records = fetch(query, retmax=num_papers, sleep_sec=sleep)
        except requests.HTTPError as e:
            print(f"[WARN] ESearch failed for {full_name}: {e}")
            records = []
        data_blocks.append({
            "faculty_full_name": full_name,
            "affiliation": aff,
            "query": query,
            "count": len(records),
            "records": records,
        })
        time.sleep(sleep)

    return {
        "query": {"affiliation": affiliation or None, "num_papers": num_papers, "faculty_count": len(faculty_rows)},
        "generated_at": dt.datetime.utcnow().isoformat() + "Z",
        "ncbi_email_present": bool(NCBI_EMAIL),
        "ncbi_api_key_present": bool(NCBI_API_KEY),
        "data": data_blocks,
    }


# -----------------------------------------------------------------------------
# load_data
# -----------------------------------------------------------------------------

def load_data(payload: Dict[str, Any], db_path: str = "arcc.db", validate: bool = True) -> bool:
    """Persist payload to arcc.db (people, pubs, author_pub_relation).
    
    Args:
        payload: Data from run_search
        db_path: Database path
        validate: If True, validates author appears in publication authors
    
    Returns:
        True if successful
    """
    if not Path(db_path).exists():
        print(f" Database not found: {db_path}")
        print(" Run 'python etl/init_db.py' first")
        return False

    conn = connect_db(db_path)
    stats = {"new": 0, "updated": 0, "skipped_validation": 0, "skipped_duplicate": 0}
    try:
        for block in payload.get("data", []):
            full_name = block["faculty_full_name"]
            aff = block.get("affiliation")
            norm = _normalize_name(full_name)
            records = block.get("records", [])
            try:
                person_id = upsert_person(conn, norm, role="PI", affiliation=aff)
                for rec in records:
                    pmid = rec.get("pmid")
                    authors = rec.get("authors", [])

                    if validate and full_name:
                        is_valid, _ = validate_author_in_publication(full_name, authors)
                        if not is_valid:
                            stats["skipped_validation"] += 1
                            continue

                    existing_id = check_duplicate_pmid(conn, pmid)
                    if existing_id:
                        stats["updated"] += 1
                    else:
                        stats["new"] += 1

                    pub_id = upsert_pub_and_link(conn, rec, project_id=None)
                    upsert_collaborations_for_pub(
                        conn, person_id, pub_id,
                        rec.get("authors", []),
                        full_name,
                    )
                conn.commit()
            except Exception as e:
                conn.rollback()
                print(f"[ERROR] persist failed for {full_name}: {e}")

        total = stats["new"] + stats["updated"]
        print(f" Persisted {total} pubs ({stats['new']} new, {stats['updated']} updated)")
        if stats["skipped_validation"]:
            print(f" Skipped {stats['skipped_validation']} (author not in pub)")
        return True
    finally:
        conn.close()


# -----------------------------------------------------------------------------
# parse_args, main
# -----------------------------------------------------------------------------

def parse_args():
    ap = argparse.ArgumentParser(description="Harvest PubMed publications per faculty list.")
    ap.add_argument("--csv", required=True, help="Faculty CSV (must include full_name)")
    ap.add_argument("--affiliation", default="", help="Default affiliation filter")
    ap.add_argument("--num-papers", type=int, default=10)
    ap.add_argument("-o", "--out", help="Output JSON path")
    ap.add_argument("--db", default="arcc.db")
    ap.add_argument("--persist", action="store_true", help="Load into arcc.db")
    ap.add_argument("--sleep", type=float, default=0.34)
    return ap.parse_args()


def main():
    args = parse_args()
    if not args.persist and not args.out:
        print(" Provide --persist and/or -o/--out")
        return

    payload = run_search(
        csv_path=args.csv,
        affiliation=args.affiliation,
        num_papers=args.num_papers,
        sleep=args.sleep,
    )

    if args.persist:
        load_data(payload, args.db)
    if args.out:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f" Saved to {args.out}")


if __name__ == "__main__":
    main()
