"""
NIH RePORTER ETL
- Queries via POST /v2/projects/search
- Normalizes into grants_core, grants_fy
- Can export JSON or load to arcc.db

Example:
    python nih.py --terms "abdominal aortic aneurysm" --fiscal-years 2024 2025 -o nih_aaa.json
    python nih.py --core-project-nums K23DK128569 -o nih_cores.json --load-db
"""

import argparse
import json
import sys
import time
import datetime as dt
from types import SimpleNamespace
from typing import Any, Dict, List

import requests
from tqdm import tqdm
from pathlib import Path

API_URL = "https://api.reporter.nih.gov/v2/projects/search"


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def _build_payload(args, offset: int, limit: int) -> Dict[str, Any]:
    criteria: Dict[str, Any] = {}
    if args.terms:
        criteria["text_search"] = {"search_text": " ".join(args.terms)}
    if args.activity_codes:
        criteria["activity_codes"] = args.activity_codes
    if args.ics:
        criteria["ic"] = args.ics
    if args.fiscal_years:
        criteria["fiscal_years"] = args.fiscal_years
    if args.core_project_nums:
        criteria["core_project_nums"] = args.core_project_nums

    return {
        "criteria": criteria,
        "include_fields": [
            "ProjectNum", "CoreProjectNum", "ProjectTitle", "AbstractText",
            "PrincipalInvestigators", "Organization", "Agency",
            "AwardAmount", "FiscalYear", "ProjectStartDate", "ProjectEndDate", "ActivityCode",
        ],
        "offset": offset,
        "limit": min(max(1, limit), 500),
    }


def _infer_status(start_iso: str | None, end_iso: str | None) -> str:
    today = dt.date.today()
    try:
        if end_iso:
            end_d = dt.date.fromisoformat(end_iso[:10])
            return "completed" if end_d < today else "active"
    except Exception:
        pass
    return "unknown"


# -----------------------------------------------------------------------------
# fetch
# -----------------------------------------------------------------------------

def fetch(args, offset: int, limit: int) -> Dict[str, Any]:
    """Fetch one page of raw results from NIH RePORTER API."""
    payload = _build_payload(args, offset, limit)
    resp = requests.post(API_URL, json=payload, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    if getattr(args, "debug", False) and offset == 0:
        results = data.get("results", [])
        print("\n=== DEBUG: raw response (first page) ===")
        print("criteria:", json.dumps(payload["criteria"], indent=2))
        print("sample:", json.dumps(results[:3], indent=2)[:2000], "...\n")
    return data


# -----------------------------------------------------------------------------
# normalize
# -----------------------------------------------------------------------------

def normalize(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Normalize raw RePORTER rows into grants_core and grants_fy.
    Input: one row per fiscal year. 
    Output: grants_core, grants_fy.
    """
    core_map: Dict[str, Dict[str, Any]] = {}
    fy_rows: List[Dict[str, Any]] = []

    for row in results:
        core = row.get("core_project_num")
        if not core:
            continue

        start = row.get("project_start_date")
        end = row.get("project_end_date")
        status = _infer_status(start, end)
        mech = row.get("activity_code")
        org = (row.get("organization") or {}).get("org_name")
        pis = row.get("principal_investigators") or []
        pi_names = [pi.get("full_name") for pi in pis if isinstance(pi, dict) and pi.get("full_name")]
        ics = [fic.get("ic_code") for fic in (row.get("funding_ics") or []) if fic.get("ic_code")]

        if core not in core_map:
            core_map[core] = {
                "core_project_num": core,
                "agency": "NIH",
                "status": status,
                "mechanism": mech,
                "project_start": start,
                "project_end": end,
                "latest_title": row.get("project_title"),
                "latest_abstract": row.get("abstract_text"),
                "latest_org_name": org,
                "latest_pi_names": pi_names,
                "funding_ics": ics,
                "max_fiscal_year": row.get("fiscal_year"),
            }
        else:
            c = core_map[core]
            if start and (not c["project_start"] or start < c["project_start"]):
                c["project_start"] = start
            if end and (not c["project_end"] or end > c["project_end"]):
                c["project_end"] = end
            fy = row.get("fiscal_year")
            if isinstance(fy, int) and (c["max_fiscal_year"] is None or fy >= c["max_fiscal_year"]):
                c["max_fiscal_year"] = fy
                c["latest_title"] = row.get("project_title")
                c["latest_abstract"] = row.get("abstract_text")
                c["latest_org_name"] = org
                c["latest_pi_names"] = pi_names
            if status == "active":
                c["status"] = "active"
            if not c["mechanism"] and mech:
                c["mechanism"] = mech
            c["funding_ics"] = sorted(list({*c["funding_ics"], *ics}))

        fy_rows.append({
            "core_project_num": core,
            "project_num": row.get("project_num"),
            "fiscal_year": row.get("fiscal_year"),
            "total_cost_fy": row.get("award_amount"),
            "org_name": org,
            "pi_names": pi_names,
            "title": row.get("project_title"),
            "abstract": row.get("abstract_text"),
            "funding_ics": ics,
        })

    core_list = []
    id_map: Dict[str, int] = {}
    for idx, core_num in enumerate(sorted(core_map.keys()), start=1):
        rec = core_map[core_num]
        id_map[core_num] = idx
        core_list.append({
            "id": idx,
            "core_project_num": rec["core_project_num"],
            "agency": rec["agency"],
            "status": rec["status"],
            "mechanism": rec["mechanism"],
            "project_start": rec["project_start"],
            "project_end": rec["project_end"],
            "funding_ics": rec["funding_ics"],
            "latest_title": rec["latest_title"],
            "latest_abstract": rec["latest_abstract"],
            "latest_org_name": rec["latest_org_name"],
            "latest_pi_names": rec["latest_pi_names"],
        })

    fy_list = []
    for r in fy_rows:
        core_num = r["core_project_num"]
        if core_num not in id_map:
            continue
        fy_list.append({
            "grant_id": id_map[core_num],
            "project_num": r["project_num"],
            "fiscal_year": r["fiscal_year"],
            "total_cost_fy": r["total_cost_fy"],
            "org_name": r["org_name"],
            "pi_names": r["pi_names"],
            "title": r["title"],
            "abstract": r["abstract"],
            "funding_ics": r["funding_ics"],
        })

    return {"grants_core": core_list, "grants_fy": fy_list}


# -----------------------------------------------------------------------------
# run_search
# -----------------------------------------------------------------------------

def run_search(
    terms: List[str] = None,
    activity_codes: List[str] = None,
    ics: List[str] = None,
    fiscal_years: List[int] = None,
    core_project_nums: List[str] = None,
    limit: int = 500,
    max_pages: int = 50,
    sleep: float = 0.25,
    debug: bool = False,
) -> Dict[str, Any]:
    """Run full search, paginate, normalize, return payload."""
    args = SimpleNamespace(
        terms=terms or [],
        activity_codes=activity_codes or [],
        ics=ics or [],
        fiscal_years=fiscal_years or [],
        core_project_nums=core_project_nums or [],
        limit=limit,
        max_pages=max_pages,
        sleep=sleep,
        debug=debug,
    )
    all_results: List[dict] = []
    offset = 0

    for _ in tqdm(range(args.max_pages), desc="NIH RePORTER"):
        if offset > 14999:
            break
        data = fetch(args, offset, args.limit)
        results = data.get("results", [])
        if not results:
            break
        all_results.extend(results)
        offset += len(results)
        if len(results) < args.limit:
            break
        time.sleep(args.sleep)

    normalized = normalize(all_results)
    return {
        "query": {
            "terms": terms,
            "activity_codes": activity_codes,
            "ics": ics,
            "fiscal_years": fiscal_years,
            "core_project_nums": core_project_nums,
            "retrieved": len(all_results),
            "timestamp": dt.datetime.utcnow().isoformat() + "Z",
        },
        "grants_core": normalized["grants_core"],
        "grants_fy": normalized["grants_fy"],
    }


# -----------------------------------------------------------------------------
# load_data
# -----------------------------------------------------------------------------

def load_data(payload: Dict[str, Any], db_path: str = "arcc.db") -> bool:
    """Load normalized grants_core and grants_fy into arcc.db."""
    import sqlite3

    if not Path(db_path).exists():
        print(f" Database not found: {db_path}")
        print(" Run 'python etl/init_db.py' first")
        return False

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        cur = conn.cursor()
        core_list = payload.get("grants_core", [])
        fy_list = payload.get("grants_fy", [])
        core_id_map: Dict[str, int] = {}

        for c in core_list:
            cur.execute("""
                INSERT INTO grants_core (core_project_num, agency, organization, status, mechanism, fetched_at, is_active)
                VALUES (?, ?, ?, ?, ?, datetime('now'), 1)
                ON CONFLICT(core_project_num) DO UPDATE SET
                    agency=excluded.agency, status=excluded.status, mechanism=excluded.mechanism,
                    fetched_at=datetime('now'), is_active=1
            """, (
                c["core_project_num"],
                c.get("agency", "NIH"),
                c.get("latest_org_name") or "YALE UNIVERSITY",
                c.get("status", "unknown"),
                c.get("mechanism"),
            ))
            cur.execute("SELECT id FROM grants_core WHERE core_project_num = ?", (c["core_project_num"],))
            core_id_map[c["core_project_num"]] = cur.fetchone()[0]

        for fy in fy_list:
            core_num = fy.get("core_project_num")
            if core_num not in core_id_map:
                continue
            grant_id = core_id_map[core_num]
            cur.execute("""
                INSERT INTO grants_fy (grant_id, project_num, fiscal_year, award_amount)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(grant_id, fiscal_year) DO UPDATE SET
                    project_num=excluded.project_num, award_amount=excluded.award_amount
            """, (grant_id, fy.get("project_num", ""), fy.get("fiscal_year"), fy.get("total_cost_fy")))

        conn.commit()
        print(f" Loaded {len(core_list)} grants_core, {len(fy_list)} grants_fy into {db_path}")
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
    ap = argparse.ArgumentParser(description="Fetch NIH RePORTER data.")
    ap.add_argument("--terms", nargs="+", help='Free-text search.')
    ap.add_argument("--activity-codes", nargs="+", help="R01 R21 K23 ...")
    ap.add_argument("--ics", nargs="+", help="IC codes (HL NS DK)")
    ap.add_argument("--fiscal-years", nargs="+", type=int, help="Fiscal years")
    ap.add_argument("--core-project-nums", nargs="+", help="Exact cores")
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--max-pages", type=int, default=50)
    ap.add_argument("--sleep", type=float, default=0.25)
    ap.add_argument("-o", "--out", help="Output JSON filepath")
    ap.add_argument("--load-db", action="store_true", help="Load into arcc.db")
    ap.add_argument("--db", default="arcc.db", help="Database path")
    ap.add_argument("--debug", action="store_true")
    return ap.parse_args()


def main():
    args = parse_args()

    if not args.out and not args.load_db:
        print(" Provide -o/--out and/or --load-db")
        return
    if not any([args.terms, args.activity_codes, args.ics, args.fiscal_years, args.core_project_nums]):
        print("ERROR: Provide at least one of --terms / --activity-codes / --ics / --fiscal-years / --core-project-nums", file=sys.stderr)
        sys.exit(2)

    payload = run_search(
        terms=args.terms,
        activity_codes=args.activity_codes,
        ics=args.ics,
        fiscal_years=args.fiscal_years,
        core_project_nums=args.core_project_nums,
        limit=args.limit,
        max_pages=args.max_pages,
        sleep=args.sleep,
        debug=args.debug,
    )

    if args.load_db:
        load_data(payload, args.db)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"Saved to {args.out}")

    cores = len(payload["grants_core"])
    fy_rows = len(payload["grants_fy"])
    print(f" cores: {cores}, fy_rows: {fy_rows}")


if __name__ == "__main__":
    main()
