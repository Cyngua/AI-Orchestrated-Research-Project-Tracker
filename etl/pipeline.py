"""
Unified data fetch pipeline.
Runs PubMed, NIH RePORTER, and/or Grants.gov fetchers in one place.

Examples:
    # Fetch only grants opportunities (e.g. quick update)
    python etl/pipeline.py --grantsgov

    # Fetch pubmed + grantsgov
    python etl/pipeline.py --pubmed --grantsgov

    # Fetch all sources with custom params
    python etl/pipeline.py --all --db arcc.db

    # Use env toggles (PIPELINE_FETCH_GRANTSGOV=false to skip grantsgov)
    python etl/pipeline.py --all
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
        statuses=cfg.get("statuses", "posted|forecasted"),
        aln=cfg.get("aln"),
        fetch_details=cfg.get("details", True),
    )
    success = load_data(payload["results"], payload["query"], db_path)
    if success:
        print(f" Grants.gov: {payload['count']} opportunities")
    return success


def parse_args():
    ap = argparse.ArgumentParser(
        description="Unified data fetch pipeline for PubMed, NIH, Grants.gov.",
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
    elif not (run_pubmed_flag or run_nih_flag or run_grantsgov_flag):
        print(" Specify at least one source: --pubmed, --nih, --grantsgov, --sources pubmed,nih,grantsgov, or --all")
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

    if run_pubmed_flag:
        results["pubmed"] = run_pubmed(
            db_path,
            csv_path=args.pubmed_csv,
            affiliation=args.pubmed_affiliation,
            num_papers=args.pubmed_num_papers,
        )
    else:
        results["pubmed"] = None  # skipped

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
