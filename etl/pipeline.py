"""
Unified data fetch pipeline.
Runs PubMed, NIH RePORTER, and/or Grants.gov fetchers in one place.
Also handles project generation from publications (auto) and synthetic projects (on-demand).

Examples:
    # Fetch only grants opportunities (e.g. quick update)
    python etl/pipeline.py --grantsgov

    # Fetch pubmed + grantsgov
    python etl/pipeline.py --pubmed --grantsgov

    # Fetch all sources with custom params
    python etl/pipeline.py --all --db arcc.db

    # Use env toggles (PIPELINE_FETCH_GRANTSGOV=false to skip grantsgov)
    python etl/pipeline.py --all

    # Generate synthetic ongoing projects (on-demand)
    python etl/pipeline.py --synthetic --num-per-pi 5

    # Just convert publications to projects (manual trigger)
    python etl/pipeline.py --projects-from-pubs
"""

import argparse
import sys
from pathlib import Path

# Add project root for imports
PROJECT_ROOT = Path(__file__).parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def run_pubmed(db_path: str, csv_path: str = None, affiliation: str = "", num_papers: int = 10, **kwargs) -> bool:
    """Run PubMed fetch and load to DB."""
    from config.pipeline_config import DEFAULT_PUBMED
    from etl.pubmed import run_search, load_data

    cfg = {**DEFAULT_PUBMED, **kwargs}
    csv_path = csv_path or cfg["csv_path"]
    if not Path(csv_path).exists():
        print(f" [SKIP] PubMed: faculty CSV not found: {csv_path}")
        return False

    print("\n=== PubMed ===")
    payload = run_search(
        csv_path=csv_path,
        affiliation=affiliation or cfg["affiliation"],
        num_papers=num_papers,
        sleep=cfg.get("sleep", 0.34),
    )
    success = load_data(payload, db_path)
    if success:
        total = sum(b["count"] for b in payload.get("data", []))
        print(f" PubMed: {total} publications from {len(payload.get('data', []))} faculty")
    return success


def run_nih(db_path: str, terms: list = None, fiscal_years: list = None, **kwargs) -> bool:
    """Run NIH RePORTER fetch and load to DB."""
    from config.pipeline_config import DEFAULT_NIH
    from etl.nih import run_search, load_data

    cfg = {**DEFAULT_NIH, **kwargs}
    terms = terms or cfg.get("terms")
    fiscal_years = fiscal_years or cfg.get("fiscal_years")

    if not terms and not fiscal_years and not cfg.get("activity_codes") and not cfg.get("ics") and not cfg.get("core_project_nums"):
        print(" [SKIP] NIH: provide --nih-terms or --nih-fiscal-years (or set in config)")
        return False

    print("\n=== NIH RePORTER ===")
    payload = run_search(
        terms=terms,
        fiscal_years=fiscal_years,
        activity_codes=cfg.get("activity_codes"),
        ics=cfg.get("ics"),
        core_project_nums=cfg.get("core_project_nums"),
        limit=cfg.get("limit", 500),
        max_pages=cfg.get("max_pages", 5),
        sleep=cfg.get("sleep", 0.25),
    )
    success = load_data(payload, db_path)
    if success:
        print(f" NIH: {len(payload['grants_core'])} grants_core, {len(payload['grants_fy'])} grants_fy")
    return success


def run_grantsgov(db_path: str, keyword: str = None, **kwargs) -> bool:
    """Run Grants.gov fetch and load to DB."""
    from config.pipeline_config import DEFAULT_GRANTSGOV
    from etl.grantsgov import run_search, load_data

    cfg = {**DEFAULT_GRANTSGOV, **kwargs}
    keyword = keyword or cfg.get("keyword")
    if not keyword:
        print(" [SKIP] Grants.gov: provide --grantsgov-keyword (or set in config)")
        return False

    print("\n=== Grants.gov ===")
    payload = run_search(
        keyword=keyword,
        rows=cfg.get("rows", 50),
        pages=cfg.get("pages", 2),
        statuses=cfg.get("statuses"),
        aln=cfg.get("aln"),
        fetch_details=cfg.get("details", True),
    )
    success = load_data(payload["results"], payload["query"], db_path)
    if success:
        print(f" Grants.gov: {payload['count']} opportunities")
    return success


def run_projects_from_pubs(db_path: str) -> bool:
    """Convert publications to inactive projects (auto after pubmed fetch)."""
    from etl.generate_projects import run_projects_from_publications

    print("\n=== Publications → Projects ===")
    result = run_projects_from_publications(db_path)
    if result["success"]:
        print(f" Created {result['projects_created']} inactive projects from {result['pubs_processed']} publications")
        return True
    print(f" Error: {result.get('error')}")
    return False


def run_synthetic(db_path: str, num_per_pi: int = 3, pi_ids: list = None) -> bool:
    """Generate synthetic ongoing projects for PIs (on-demand)."""
    from etl.generate_projects import run_synthetic_projects

    print("\n=== Synthetic Projects ===")
    result = run_synthetic_projects(db_path, num_per_pi=num_per_pi, pi_ids=pi_ids)
    if result["success"]:
        print(f" Created {result['projects_created']} synthetic projects for {result['pis_processed']} PIs")
        return True
    print(f" Error: {result.get('error')}")
    return False


def run_refresh_is_active(db_path: str, years: int = 3) -> bool:
    """Refresh is_active flags based on fetched_at timestamp (3-year rule)."""
    import sqlite3
    try:
        from etl.pubmed_helper import refresh_is_active
    except ImportError:
        from pubmed_helper import refresh_is_active

    print(f"\n=== Refresh is_active ({years}-year rule) ===")
    try:
        conn = sqlite3.connect(db_path)
        results = refresh_is_active(conn, years=years)
        conn.close()
        for table, count in results.items():
            if count >= 0:
                print(f" {table}: updated")
            else:
                print(f" {table}: skipped (column missing)")
        return True
    except Exception as e:
        print(f" Error: {e}")
        return False


def parse_args():
    ap = argparse.ArgumentParser(
        description="Unified data fetch pipeline for PubMed, NIH, Grants.gov, and project generation.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    # Source selection
    ap.add_argument("--all", action="store_true", help="Run all enabled sources")
    ap.add_argument("--pubmed", action="store_true", help="Fetch PubMed publications")
    ap.add_argument("--nih", action="store_true", help="Fetch NIH RePORTER grants")
    ap.add_argument("--grantsgov", action="store_true", help="Fetch Grants.gov opportunities")
    ap.add_argument(
        "--sources",
        metavar="LIST",
        help="Comma-separated: pubmed,nih,grantsgov (alternative to flags)",
    )

    # Project generation
    ap.add_argument("--projects-from-pubs", action="store_true",
                    help="Convert publications to inactive projects (runs auto after pubmed)")
    ap.add_argument("--synthetic", action="store_true",
                    help="Generate synthetic ongoing projects for PIs (on-demand)")
    ap.add_argument("--num-per-pi", type=int, default=3,
                    help="Number of synthetic projects per PI")
    ap.add_argument("--skip-auto-projects", action="store_true",
                    help="Skip auto pub→project conversion after pubmed fetch")

    # Maintenance
    ap.add_argument("--refresh-is-active", action="store_true",
                    help="Update is_active flags based on fetched_at (3-year rule)")
    ap.add_argument("--active-years", type=int, default=3,
                    help="Years threshold for is_active (default: 3)")

    # Common
    ap.add_argument("--db", default="arcc.db", help="Database path")

    # PubMed overrides
    ap.add_argument("--pubmed-csv", help="Faculty CSV path")
    ap.add_argument("--pubmed-affiliation", default="", help="Affiliation filter")
    ap.add_argument("--pubmed-num-papers", type=int, default=10)

    # NIH overrides
    ap.add_argument("--nih-terms", nargs="+", help="Search terms")
    ap.add_argument("--nih-fiscal-years", nargs="+", type=int, help="Fiscal years")
    ap.add_argument("--nih-max-pages", type=int, default=5)

    # Grants.gov overrides
    ap.add_argument("--grantsgov-keyword", help="Search keyword")
    ap.add_argument("--grantsgov-pages", type=int, default=2)
    ap.add_argument("--grantsgov-details", action="store_true", default=True, help="Fetch full details")
    ap.add_argument("--no-grantsgov-details", action="store_false", dest="grantsgov_details")

    return ap.parse_args()


def main():
    args = parse_args()

    # Resolve which sources to run
    run_pubmed_flag = args.pubmed
    run_nih_flag = args.nih
    run_grantsgov_flag = args.grantsgov

    if args.sources:
        src = [s.strip().lower() for s in args.sources.split(",")]
        run_pubmed_flag = "pubmed" in src
        run_nih_flag = "nih" in src
        run_grantsgov_flag = "grantsgov" in src
    elif args.all:
        from config.pipeline_config import fetch_pubmed_enabled, fetch_nih_enabled, fetch_grantsgov_enabled
        run_pubmed_flag = fetch_pubmed_enabled()
        run_nih_flag = fetch_nih_enabled()
        run_grantsgov_flag = fetch_grantsgov_enabled()

    # Check if any action is requested
    any_fetch = run_pubmed_flag or run_nih_flag or run_grantsgov_flag
    any_project = args.projects_from_pubs or args.synthetic
    any_maintenance = args.refresh_is_active
    if not any_fetch and not any_project and not any_maintenance:
        print(" Specify at least one action:")
        print("   Data fetch:   --pubmed, --nih, --grantsgov, --sources, --all")
        print("   Projects:     --projects-from-pubs, --synthetic")
        print("   Maintenance:  --refresh-is-active")
        sys.exit(1)

    db_path = args.db
    if not Path(db_path).is_absolute():
        db_path = str(PROJECT_ROOT / db_path)
    if not Path(db_path).exists():
        print(f" Database not found: {db_path}")
        print(" Run: python etl/init_db.py")
        sys.exit(1)

    print(f"Running pipeline...")
    results = {}

    # --- Data Fetch ---
    if run_pubmed_flag:
        results["pubmed"] = run_pubmed(
            db_path,
            csv_path=args.pubmed_csv,
            affiliation=args.pubmed_affiliation,
            num_papers=args.pubmed_num_papers,
        )
        # Auto: convert publications to projects after pubmed fetch
        if results["pubmed"] and not args.skip_auto_projects:
            results["pub_to_project"] = run_projects_from_pubs(db_path)
    else:
        results["pubmed"] = None

    if run_nih_flag:
        results["nih"] = run_nih(
            db_path,
            terms=args.nih_terms,
            fiscal_years=args.nih_fiscal_years,
            max_pages=args.nih_max_pages,
        )
    else:
        results["nih"] = None

    if run_grantsgov_flag:
        results["grantsgov"] = run_grantsgov(
            db_path,
            keyword=args.grantsgov_keyword,
            pages=args.grantsgov_pages,
            details=args.grantsgov_details,
        )
    else:
        results["grantsgov"] = None

    # --- Project Generation (manual triggers) ---
    if args.projects_from_pubs and "pub_to_project" not in results:
        results["pub_to_project"] = run_projects_from_pubs(db_path)

    if args.synthetic:
        results["synthetic"] = run_synthetic(db_path, num_per_pi=args.num_per_pi)

    # --- Maintenance ---
    if args.refresh_is_active:
        results["refresh_is_active"] = run_refresh_is_active(db_path, years=args.active_years)

    print("\n=== Pipeline done ===")
    for name, ok in results.items():
        if ok is None:
            print(f" {name}: skipped")
        elif ok:
            print(f" {name}: ok")
        else:
            print(f" {name}: failed or skipped")


if __name__ == "__main__":
    main()
