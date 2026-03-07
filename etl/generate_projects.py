"""
Generate projects from publications and synthetic data.

Two modes:
1. Publications → Projects (auto): Convert publications to inactive projects
2. Synthetic Projects (on-demand): Generate ongoing projects based on PI research focus

Example:
    # Auto: convert pubs to projects
    python etl/generate_projects.py --from-pubs --db arcc.db

    # On-demand: generate synthetic ongoing projects
    python etl/generate_projects.py --synthetic --db arcc.db

    # Both
    python etl/generate_projects.py --from-pubs --synthetic --db arcc.db
"""

import argparse
import json
import random
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

try:
    from pubmed_helper import connect_db
except ImportError:
    from etl.pubmed_helper import connect_db

PROJECT_ROOT = Path(__file__).parent.parent
MEDICAL_KEYWORDS_PATH = PROJECT_ROOT / "app" / "medical_keywords.json"


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def _load_medical_keywords(path: Path = MEDICAL_KEYWORDS_PATH) -> Dict[str, Dict]:
    """Load medical keywords dictionary from JSON file."""
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _extract_keywords(text: str) -> Set[str]:
    """Extract keywords from text by splitting and normalizing."""
    if not text:
        return set()
    text_lower = text.lower()
    text_clean = re.sub(r"[^\w\s-]", " ", text_lower)
    words = text_clean.split()
    stop_words = {
        "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "of",
        "with", "by", "from", "as", "is", "was", "are", "were", "be", "been",
        "being", "have", "has", "had", "do", "does", "did", "will", "would",
        "could", "should", "may", "might", "must", "can", "this", "that", "these",
        "those", "it", "we", "they", "what", "which", "who", "when", "where",
        "why", "how", "all", "each", "every", "both", "few", "more", "most",
        "other", "some", "such", "no", "nor", "not", "only", "own", "same", "so",
        "than", "too", "very", "just", "now", "using", "based", "study", "results",
        "patients", "methods", "conclusions", "background", "objectives",
    }
    return {w for w in words if len(w) > 2 and w not in stop_words}


def _match_categories(keywords: Set[str], medical_keywords: Dict[str, Dict]) -> List[str]:
    """Match keywords with medical keyword categories."""
    matched = []
    kw_lower = {k.lower() for k in keywords}
    for category, data in medical_keywords.items():
        cat_kws = {k.lower() for k in data.get("keywords", [])}
        if kw_lower & cat_kws:
            matched.append(category)
            continue
        for akw in kw_lower:
            for ckw in cat_kws:
                if akw in ckw or ckw in akw:
                    matched.append(category)
                    break
            if category in matched:
                break
    return list(dict.fromkeys(matched))  # unique, preserve order


def _random_date_range() -> tuple:
    """Generate a random start/end date range for synthetic projects."""
    today = datetime.now()
    # Start: past 2 years to 6 months ago (ongoing projects started in past)
    start_offset = random.randint(-730, -180)
    start_date = today + timedelta(days=start_offset)
    # End: None (ongoing) or future
    if random.random() < 0.7:  # 70% ongoing
        end_date = None
    else:
        end_date = today + timedelta(days=random.randint(90, 730))
    return start_date.date(), end_date.date() if end_date else None


def _random_ongoing_status() -> str:
    """Get a random status for ongoing projects (excludes inactive/funded)."""
    return random.choice(["idea", "planning", "data-collection", "analysis", "manuscript", "submitted"])


# -----------------------------------------------------------------------------
# Publications to Projects
# -----------------------------------------------------------------------------

def _get_pubs_without_projects(cxn: sqlite3.Connection) -> List[Dict]:
    """Get publications that don't have associated projects."""
    cur = cxn.cursor()
    cur.execute("""
        SELECT p.id, p.pmid, p.title, p.topic, p.abstract, p.journal, p.year
        FROM pubs p
        LEFT JOIN project_pub_relation ppr ON p.id = ppr.pub_id
        WHERE ppr.pub_id IS NULL
        ORDER BY p.year DESC NULLS LAST, p.id DESC
    """)
    cols = ["id", "pmid", "title", "topic", "abstract", "journal", "year"]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _get_pub_authors(cxn: sqlite3.Connection, pub_id: int) -> List[int]:
    """Get author person_ids for a publication."""
    cur = cxn.cursor()
    cur.execute("SELECT DISTINCT person_id FROM author_pub_relation WHERE pub_id = ?", (pub_id,))
    return [r[0] for r in cur.fetchall()]


def _create_project_from_pub(cxn: sqlite3.Connection, pub: Dict) -> Optional[int]:
    """Create a project from a publication."""
    cur = cxn.cursor()
    title = pub.get("title")
    if not title:
        return None

    # Build abstract from available data
    abstract_parts = []
    if pub.get("abstract"):
        abstract_parts.append(pub["abstract"])
    elif pub.get("topic"):
        abstract_parts.append(f"Research focus: {pub['topic']}")
    if pub.get("journal"):
        abstract_parts.append(f"Published in {pub['journal']}")
    if pub.get("year"):
        abstract_parts.append(f"Year: {pub['year']}")
    abstract = ". ".join(abstract_parts) if abstract_parts else None

    # Determine dates
    year = pub.get("year")
    start_date = f"{year}-01-01" if year else None
    end_date = f"{year}-12-31" if year else None

    now = datetime.now()
    cur.execute("""
        INSERT INTO projects(title, abstract, stage, start_date, end_date, source, created_at, updated_at)
        VALUES(?, ?, 'inactive', ?, ?, 'pubmed', ?, ?)
    """, (title, abstract, start_date, end_date, now, now))
    project_id = cur.lastrowid

    # Link publication
    cur.execute("INSERT OR IGNORE INTO project_pub_relation(project_id, pub_id) VALUES(?, ?)", (project_id, pub["id"]))

    # Link authors
    for person_id in _get_pub_authors(cxn, pub["id"]):
        cur.execute("""
            INSERT OR IGNORE INTO people_project_relation(person_id, project_id, role)
            VALUES(?, ?, 'Author')
        """, (person_id, project_id))

    return project_id


def run_projects_from_publications(db_path: str = "arcc.db") -> Dict[str, Any]:
    """Convert publications without projects into inactive projects."""
    if not Path(db_path).exists():
        return {"success": False, "error": f"Database not found: {db_path}"}

    cxn = connect_db(db_path)
    try:
        pubs = _get_pubs_without_projects(cxn)
        created = 0
        for pub in pubs:
            pid = _create_project_from_pub(cxn, pub)
            if pid:
                created += 1
        cxn.commit()
        return {"success": True, "pubs_processed": len(pubs), "projects_created": created}
    except Exception as e:
        cxn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        cxn.close()


# -----------------------------------------------------------------------------
# Synthetic Projects (On-Demand)
# -----------------------------------------------------------------------------

def _get_pi_publications(cxn: sqlite3.Connection, person_id: int) -> List[Dict]:
    """Get publications for a PI."""
    cur = cxn.cursor()
    cur.execute("""
        SELECT p.id, p.title, p.topic
        FROM pubs p
        JOIN author_pub_relation apr ON apr.pub_id = p.id
        WHERE apr.person_id = ?
        ORDER BY p.year DESC NULLS LAST
    """, (person_id,))
    return [{"id": r[0], "title": r[1], "topic": r[2]} for r in cur.fetchall()]


def _extract_pi_keywords(cxn: sqlite3.Connection, person_id: int) -> Set[str]:
    """Extract keywords from a PI's publications."""
    pubs = _get_pi_publications(cxn, person_id)
    keywords = set()
    for pub in pubs:
        keywords.update(_extract_keywords(pub.get("title") or ""))
        keywords.update(_extract_keywords(pub.get("topic") or ""))
    return keywords


def _generate_project_title(category: str, pi_name: str, idx: int) -> str:
    """Generate a meaningful synthetic project title."""
    templates = [
        f"Investigation of {category.replace('_', ' ')} mechanisms",
        f"Novel approaches in {category.replace('_', ' ')} research",
        f"Clinical outcomes in {category.replace('_', ' ')}",
        f"Biomarker discovery for {category.replace('_', ' ')}",
        f"Translational {category.replace('_', ' ')} study",
    ]
    return f"{random.choice(templates)} (PI: {pi_name})"


def _create_synthetic_projects_for_pi(
    cxn: sqlite3.Connection,
    person_id: int,
    pi_name: str,
    categories: List[str],
    num_projects: int = 3,
) -> List[int]:
    """Create synthetic ongoing projects for a PI."""
    if not categories:
        categories = ["clinical_research", "translational_medicine"]

    cur = cxn.cursor()
    project_ids = []
    now = datetime.now()

    for i in range(num_projects):
        category = random.choice(categories)
        title = _generate_project_title(category, pi_name, i + 1)
        start_date, end_date = _random_date_range()
        status = _random_ongoing_status()

        cur.execute("""
            INSERT INTO projects(title, abstract, stage, start_date, end_date, source, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, 'synthetic', ?, ?)
        """, (title, f"Synthetic project in {category.replace('_', ' ')}", status, start_date, end_date, now, now))
        project_id = cur.lastrowid

        cur.execute("""
            INSERT OR IGNORE INTO people_project_relation(person_id, project_id, role)
            VALUES(?, ?, 'PI')
        """, (person_id, project_id))

        project_ids.append(project_id)

    return project_ids


def run_synthetic_projects(
    db_path: str = "arcc.db",
    num_per_pi: int = 3,
    pi_ids: List[int] = None,
) -> Dict[str, Any]:
    """Generate synthetic ongoing projects for PIs based on their research focus."""
    if not Path(db_path).exists():
        return {"success": False, "error": f"Database not found: {db_path}"}

    medical_keywords = _load_medical_keywords()
    cxn = connect_db(db_path)
    try:
        cur = cxn.cursor()
        if pi_ids:
            placeholders = ",".join("?" * len(pi_ids))
            cur.execute(f"SELECT id, full_name, first_name, last_name FROM people WHERE id IN ({placeholders})", pi_ids)
        else:
            cur.execute("SELECT id, full_name, first_name, last_name FROM people WHERE role = 'PI' ORDER BY last_name")
        pis = cur.fetchall()

        total_created = 0
        for person_id, full_name, first_name, last_name in pis:
            name = full_name or f"{first_name or ''} {last_name or ''}".strip()
            keywords = _extract_pi_keywords(cxn, person_id)
            categories = _match_categories(keywords, medical_keywords)
            project_ids = _create_synthetic_projects_for_pi(cxn, person_id, name, categories, num_per_pi)
            total_created += len(project_ids)

        cxn.commit()
        return {"success": True, "pis_processed": len(pis), "projects_created": total_created}
    except Exception as e:
        cxn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        cxn.close()


# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------

def parse_args():
    ap = argparse.ArgumentParser(description="Generate projects from publications and synthetic data.")
    ap.add_argument("--from-pubs", action="store_true", help="Convert publications to inactive projects")
    ap.add_argument("--synthetic", action="store_true", help="Generate synthetic ongoing projects for PIs")
    ap.add_argument("--num-per-pi", type=int, default=3, help="Number of synthetic projects per PI")
    ap.add_argument("--db", default="arcc.db", help="Database path")
    return ap.parse_args()


def main():
    args = parse_args()
    if not args.from_pubs and not args.synthetic:
        print(" Specify --from-pubs and/or --synthetic")
        return

    db_path = args.db
    if not Path(db_path).is_absolute():
        db_path = str(PROJECT_ROOT / db_path)

    if args.from_pubs:
        print("\n=== Publications → Projects ===")
        result = run_projects_from_publications(db_path)
        if result["success"]:
            print(f" Created {result['projects_created']} projects from {result['pubs_processed']} publications")
        else:
            print(f" Error: {result.get('error')}")

    if args.synthetic:
        print("\n=== Synthetic Projects ===")
        result = run_synthetic_projects(db_path, num_per_pi=args.num_per_pi)
        if result["success"]:
            print(f" Created {result['projects_created']} synthetic projects for {result['pis_processed']} PIs")
        else:
            print(f" Error: {result.get('error')}")


if __name__ == "__main__":
    main()
