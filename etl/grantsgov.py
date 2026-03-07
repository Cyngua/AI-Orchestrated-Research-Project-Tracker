"""
Grants.gov ETL
- Queries search2 API, optionally fetches opportunity details
- Normalizes into grants_opportunity format
- Can export JSON or load to arcc.db

Example:
    python grantsgov.py --keyword "vascular OR aneurysm" --rows 50 --pages 2 -o grants.json
    python grantsgov.py --keyword "health research" --details --load-db
"""

import argparse
import json
import os
import datetime as dt
from typing import Any, Dict, List, Optional

import requests
from tqdm import tqdm
from pathlib import Path

SEARCH_URL = "https://api.grants.gov/v1/api/search2"
DETAIL_URL = "https://api.grants.gov/v1/api/fetchOpportunity"


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def _parse_date_us(s: Optional[str]) -> Optional[str]:
    """Convert 'MM/DD/YYYY' -> 'YYYY-MM-DD' (or return None)."""
    if not s:
        return None
    try:
        m, d, y = s.split("/")
        return f"{y}-{int(m):02d}-{int(d):02d}"
    except Exception:
        return None


def _normalize_hit(h: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize search hit (basic fields)."""
    return {
        "grantsgov_id": h.get("id"),
        "opportunity_number": h.get("number"),
        "title": h.get("title"),
        "agency_code": h.get("agencyCode"),
        "agency_name": h.get("agencyName"),
        "opp_status": h.get("oppStatus"),
        "doc_type": h.get("docType"),
        "open_date": _parse_date_us(h.get("openDate")),
        "close_date": _parse_date_us(h.get("closeDate")),
        "aln_list": h.get("alnist", []),
        "opportunity_category": h.get("opportunityCategory"),
        "post_date": _parse_date_us(h.get("postDate")),
        "archive_date": _parse_date_us(h.get("archiveDate")),
    }


def _normalize_detailed_hit(details: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize detailed opportunity (from fetchOpportunity API)."""
    synopsis = details.get("synopsis", {})
    return {
        "grantsgov_id": details.get("id"),
        "opportunity_number": details.get("opportunityNumber"),
        "title": details.get("opportunityTitle"),
        "agency_code": details.get("owningAgencyCode"),
        "agency_name": synopsis.get("agencyDetails", {}).get("agencyName"),
        "opp_status": details.get("ost", "").lower(),
        "doc_type": details.get("docType"),
        "open_date": _parse_date_us(synopsis.get("postingDate")),
        "close_date": _parse_date_us(synopsis.get("responseDate")),
        "post_date": _parse_date_us(synopsis.get("postingDate")),
        "archive_date": _parse_date_us(synopsis.get("archiveDate")),
        "description": synopsis.get("synopsisDesc", ""),
        "award_ceiling": synopsis.get("awardCeiling"),
        "award_floor": synopsis.get("awardFloor"),
        "cost_sharing": synopsis.get("costSharing", False),
        "applicant_eligibility": synopsis.get("applicantEligibilityDesc", ""),
        "agency_contact_name": synopsis.get("agencyContactName", ""),
        "agency_contact_phone": synopsis.get("agencyContactPhone", ""),
        "agency_contact_email": synopsis.get("agencyContactEmail", ""),
        "funding_desc_link": synopsis.get("fundingDescLinkUrl", ""),
        "opportunity_category": details.get("opportunityCategory", {}).get("description", ""),
        "revision": details.get("revision"),
        "listed": details.get("listed"),
        "publisher_uid": details.get("publisherUid"),
        "modified_comments": details.get("modifiedComments", ""),
    }


def _fetch_opportunity_details(opportunity_id: str) -> Dict[str, Any]:
    """Fetch detailed info for a single opportunity."""
    try:
        response = requests.post(DETAIL_URL, json={"opportunityId": opportunity_id}, timeout=30)
        response.raise_for_status()
        data = response.json()
        if data.get("errorcode") != 0:
            return {}
        return data.get("data", {})
    except Exception as e:
        print(f" Error fetching details for {opportunity_id}: {e}")
        return {}


def _search_once(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Execute one search request."""
    r = requests.post(SEARCH_URL, json=payload, timeout=30)
    r.raise_for_status()
    data = r.json().get("data", {})
    return {
        "hitCount": data.get("hitCount", 0),
        "hits": data.get("oppHits", []) or [],
    }


# -----------------------------------------------------------------------------
# fetch
# -----------------------------------------------------------------------------

def fetch(
    keyword: str,
    rows: int = 50,
    start_record: int = 0,
    statuses: str = "posted|forecasted",
    aln: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch one page of search results (raw hits)."""
    payload = {
        "rows": rows,
        "startRecordNum": start_record,
        "keyword": keyword,
        "oppStatuses": statuses,
    }
    if aln:
        payload["aln"] = aln
    return _search_once(payload)


# -----------------------------------------------------------------------------
# normalize
# -----------------------------------------------------------------------------

def normalize(hit: Dict[str, Any], fetch_details: bool = False) -> Dict[str, Any]:
    """Normalize a raw hit; if fetch_details, fetch and normalize full opportunity."""
    if fetch_details:
        opp_id = hit.get("id")
        if opp_id:
            details = _fetch_opportunity_details(opp_id)
            if details:
                result = _normalize_detailed_hit(details)
                # Detailed API often returns empty "ost"; fall back to search hit's oppStatus
                if not (result.get("opp_status") or "").strip():
                    fallback = (hit.get("oppStatus") or "").strip().lower()
                    result["opp_status"] = fallback if fallback in ("posted", "forecasted", "closed", "archived") else "posted"
                return result
    return _normalize_hit(hit)


# -----------------------------------------------------------------------------
# run_search
# -----------------------------------------------------------------------------

def run_search(
    keyword: str,
    rows: int = 50,
    pages: int = 1,
    start: int = 0,
    statuses: str = "posted|forecasted",
    aln: Optional[str] = None,
    fetch_details: bool = False,
) -> Dict[str, Any]:
    """Run full search (all pages), optionally fetch details per opportunity."""
    results: List[Dict[str, Any]] = []
    total_seen = 0
    start_record = start

    for p in tqdm(range(pages), desc="Grants.gov"):
        page = fetch(keyword=keyword, rows=rows, start_record=start_record, statuses=statuses, aln=aln)
        hits = page["hits"]
        if not hits:
            break

        it = tqdm(hits, desc="Opportunities", leave=False) if fetch_details else hits
        for h in it:
            results.append(normalize(h, fetch_details=fetch_details))

        total_seen += len(hits)
        start_record += rows
        if total_seen >= page.get("hitCount", total_seen):
            break

    return {
        "query": {
            "keyword": keyword,
            "statuses": statuses,
            "aln": aln,
            "rows": rows,
            "pages": pages,
            "start": start,
        },
        "generated_at": dt.datetime.utcnow().isoformat() + "Z",
        "count": len(results),
        "results": results,
    }


# -----------------------------------------------------------------------------
# load_data
# -----------------------------------------------------------------------------

def load_data(results: List[Dict[str, Any]], query_info: Dict[str, Any], db_path: str = "arcc.db") -> bool:
    """Load search results into arcc.db (grants_opportunity, grants_search_queries)."""
    if not Path(db_path).exists():
        print(f" Database not found: {db_path}")
        print(" Run 'python etl/init_db.py' first")
        return False

    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO grants_search_queries
            (keyword, statuses, agencies, category, aln, rows_per_page, pages_requested,
             start_record, total_results, output_file)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            query_info.get("keyword", ""),
            query_info.get("statuses", ""),
            query_info.get("agencies", ""),
            query_info.get("category", ""),
            query_info.get("aln"),
            query_info.get("rows", 0),
            query_info.get("pages", 0),
            query_info.get("start", 0),
            len(results),
            None,
        ))

        valid = [opp for opp in results if opp.get('grantsgov_id') is not None]
        skipped = len(results) - len(valid)
        if skipped:
            print(f" Filtered out {skipped} opportunities (no grantsgov_id)")
        if not valid:
            print(" No valid opportunities to load")
            return True

        for opp in valid:
            cur.execute("""
                INSERT INTO grants_opportunity
                (grantsgov_id, opportunity_number, title, agency_code, agency_name,
                 opp_status, doc_type, open_date, close_date, post_date, archive_date,
                 opportunity_category, description, award_ceiling, award_floor, cost_sharing,
                 applicant_eligibility, agency_contact_name, agency_contact_phone,
                 agency_contact_email, funding_desc_link, revision, listed, publisher_uid,
                 modified_comments, fetched_at, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), 1)
                ON CONFLICT(grantsgov_id) DO UPDATE SET
                    opportunity_number=excluded.opportunity_number, title=excluded.title,
                    agency_code=excluded.agency_code, agency_name=excluded.agency_name,
                    opp_status=excluded.opp_status, doc_type=excluded.doc_type,
                    open_date=excluded.open_date, close_date=excluded.close_date,
                    post_date=excluded.post_date, archive_date=excluded.archive_date,
                    opportunity_category=excluded.opportunity_category, description=excluded.description,
                    award_ceiling=excluded.award_ceiling, award_floor=excluded.award_floor,
                    cost_sharing=excluded.cost_sharing, applicant_eligibility=excluded.applicant_eligibility,
                    agency_contact_name=excluded.agency_contact_name, agency_contact_phone=excluded.agency_contact_phone,
                    agency_contact_email=excluded.agency_contact_email, funding_desc_link=excluded.funding_desc_link,
                    revision=excluded.revision, listed=excluded.listed, publisher_uid=excluded.publisher_uid,
                    modified_comments=excluded.modified_comments, fetched_at=datetime('now'), is_active=1
            """, (
                opp.get("grantsgov_id"),
                opp.get("opportunity_number"),
                opp.get("title"),
                opp.get("agency_code"),
                opp.get("agency_name"),
                opp.get("opp_status"),
                opp.get("doc_type"),
                opp.get("open_date"),
                opp.get("close_date"),
                opp.get("post_date"),
                opp.get("archive_date"),
                opp.get("opportunity_category"),
                opp.get("description"),
                opp.get("award_ceiling"),
                opp.get("award_floor"),
                1 if opp.get("cost_sharing") else 0,
                opp.get("applicant_eligibility"),
                opp.get("agency_contact_name"),
                opp.get("agency_contact_phone"),
                opp.get("agency_contact_email"),
                opp.get("funding_desc_link"),
                opp.get("revision"),
                opp.get("listed"),
                opp.get("publisher_uid"),
                opp.get("modified_comments"),
            ))

        conn.commit()
        print(f" Loaded {len(valid)} opportunities into {db_path}")
        return True
    except Exception as e:
        print(f" Error loading data: {e}")
        conn.rollback()
        return False
    finally:
        conn.close()


# -----------------------------------------------------------------------------
# parse_args, main
# -----------------------------------------------------------------------------

def parse_args():
    ap = argparse.ArgumentParser(description="Fetch Grants.gov opportunities.")
    ap.add_argument("--keyword", required=True, help="Search keyword")
    ap.add_argument("--statuses", default="posted|forecasted", help="Status filter")
    ap.add_argument("--aln", default=None, help="ALN/CFDA filter")
    ap.add_argument("--rows", type=int, default=50)
    ap.add_argument("--pages", type=int, default=1)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--details", action="store_true", help="Fetch full opportunity details")
    ap.add_argument("--load-db", action="store_true", help="Load into arcc.db")
    ap.add_argument("--db", default="arcc.db")
    ap.add_argument("-o", "--out", help="Output JSON path")
    return ap.parse_args()


def main():
    args = parse_args()
    if not args.load_db and not args.out:
        print(" Error: Either --load-db or -o/--out required")
        return

    payload = run_search(
        keyword=args.keyword,
        rows=args.rows,
        pages=args.pages,
        start=args.start,
        statuses=args.statuses,
        aln=args.aln,
        fetch_details=args.details,
    )

    if args.load_db:
        success = load_data(payload["results"], payload["query"], args.db)
        if success:
            print(f" Loaded {payload['count']} opportunities")
    if args.out:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f" Saved to {args.out}")


if __name__ == "__main__":
    main()
