'''
helper functions to feed fetched data into the sqlite database
'''
import sqlite3
import json
import re
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional, Tuple

ACTIVE_YEARS = 3  # Data fetched within this many years is considered active

def connect_db(db_path: str) -> sqlite3.Connection:
    cxn = sqlite3.connect(db_path)
    cxn.execute("PRAGMA foreign_keys = ON;")
    return cxn

# ---------- Name utilities ----------
def normalize_author_name(author_data: Dict[str, str]) -> Dict[str, str]:
    """Normalize author data from PubMed JSON format."""
    fore = author_data.get("fore", "").strip()
    last = author_data.get("last", "").strip()
    initials = author_data.get("initials", "").strip()
    
    # Construct full name
    full_name_parts = []
    if fore:
        full_name_parts.append(fore)
    if last:
        full_name_parts.append(last)
    full_name = " ".join(full_name_parts)
    
    # Extract middle name from forename if it contains multiple parts
    middle_name = ""
    if fore and " " in fore:
        fore_parts = fore.split()
        fore = fore_parts[0]
        middle_name = " ".join(fore_parts[1:])
    
    return {
        "first": fore,
        "middle": middle_name,
        "last": last,
        "full": full_name,
        "initials": initials
    }

# ---------- PubMed Fetched Data ----------
def upsert_person(cxn: sqlite3.Connection, norm: dict, role: str = "PI", affiliation: Optional[str] = None) -> int:
    """Upsert a person into the people table with enhanced data handling."""
    cur = cxn.cursor()
    now = get_current_timestamp()
    
    cur.execute("""
        SELECT id FROM people
        WHERE first_name = ? AND last_name = ?
        ORDER BY id LIMIT 1
    """, (norm["first"], norm["last"]))
    existing_row = cur.fetchone()
    
    if existing_row:
        person_id = int(existing_row[0])
        if affiliation and affiliation.strip():
            cur.execute("""
                UPDATE people 
                SET affiliation = ?, full_name = COALESCE(NULLIF(full_name, ''), ?),
                    fetched_at = ?, is_active = 1
                WHERE id = ?
            """, (affiliation, norm.get("full", ""), now, person_id))
        else:
            cur.execute("UPDATE people SET fetched_at = ?, is_active = 1 WHERE id = ?", (now, person_id))
        return person_id
    else:
        cur.execute("""
            INSERT INTO people(first_name, last_name, middle_name, full_name, affiliation, role, fetched_at, is_active)
            VALUES(?, ?, ?, ?, ?, ?, ?, 1)
        """, (
            norm["first"], 
            norm["last"], 
            norm.get("middle", ""), 
            norm.get("full", ""), 
            affiliation, 
            role,
            now
        ))
        return cur.lastrowid

def ensure_auto_project_for_faculty(cxn: sqlite3.Connection, person_id: int, faculty_full_name: str) -> int:
    title = f"Auto: {faculty_full_name} Recent Publications"
    cur = cxn.cursor()
    cur.execute("""
        SELECT pr.id FROM projects pr
        JOIN people_project_relation ppr ON ppr.project_id = pr.id
        WHERE pr.title = ? AND ppr.person_id = ?
        LIMIT 1
    """, (title, person_id))
    row = cur.fetchone()
    if row:
        return int(row[0])

    cur.execute("""
        INSERT INTO projects(title, abstract, stage, source)
        VALUES(?, ?, 'inactive', 'pubmed')
    """, (title, "Auto-created container for recent publications"))
    pid = cur.lastrowid
    cur.execute("""
        INSERT OR IGNORE INTO people_project_relation(person_id, project_id, role)
        VALUES(?, ?, 'PI')
    """, (person_id, pid))
    cxn.commit()
    return int(pid)

def process_authors_from_publication(cxn: sqlite3.Connection, pub_id: int, authors_json: str) -> List[int]:
    """Process authors from publication JSON and create author-publication relationships."""
    cur = cxn.cursor()
    author_ids = []
    
    try:
        authors = json.loads(authors_json) if isinstance(authors_json, str) else authors_json
    except (json.JSONDecodeError, TypeError):
        return author_ids
    
    for position, author_data in enumerate(authors, 1):
        if not isinstance(author_data, dict):
            continue
            
        # Normalize author data
        norm = normalize_author_name(author_data)
        affiliation = author_data.get("affiliation", "").strip()
        
        # Skip if no meaningful name data
        if not norm["first"] and not norm["last"]:
            continue
            
        # Upsert author to people table
        person_id = upsert_person(cxn, norm, role="Author", affiliation=affiliation)
        author_ids.append(person_id)
        
        # Create author-publication relationship
        cur.execute("""
            INSERT OR IGNORE INTO author_pub_relation(person_id, pub_id, author_position)
            VALUES(?, ?, ?)
        """, (person_id, pub_id, position))
    
    return author_ids

def upsert_pub_and_link(cxn: sqlite3.Connection, rec: dict, project_id: Optional[int] = None) -> int:
    """Upsert a publication and optionally link it to a project.
    
    Args:
        cxn: Database connection
        rec: Publication record dictionary
        project_id: Optional project ID to link the publication to. If None, publication
                   is stored but not linked to any project.
    
    Returns:
        Publication ID
    """
    cur = cxn.cursor()
    authors_json = json.dumps(rec.get("authors", []), ensure_ascii=False)
    grants_json = json.dumps(rec.get("grants", []), ensure_ascii=False)
    abstract = rec.get("abstract", "")
    now = get_current_timestamp()
    
    try:
        cur.execute("""
            INSERT INTO pubs(pmid, title, journal, year, authors_json, grants_json, abstract, fetched_at, is_active)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(pmid) DO UPDATE SET
                title=excluded.title,
                journal=excluded.journal,
                year=COALESCE(excluded.year, pubs.year),
                authors_json=excluded.authors_json,
                grants_json=excluded.grants_json,
                abstract=excluded.abstract,
                fetched_at=excluded.fetched_at,
                is_active=1
        """, (rec["pmid"], rec.get("title"), rec.get("journal"), rec.get("year"), authors_json, grants_json, abstract, now))
    except sqlite3.OperationalError:
        cur.execute("""
            INSERT INTO pubs(pmid, title, journal, year, authors_json, grants_json)
            VALUES(?, ?, ?, ?, ?, ?)
            ON CONFLICT(pmid) DO UPDATE SET
                title=excluded.title,
                journal=excluded.journal,
                year=COALESCE(excluded.year, pubs.year),
                authors_json=excluded.authors_json,
                grants_json=excluded.grants_json
        """, (rec["pmid"], rec.get("title"), rec.get("journal"), rec.get("year"), authors_json, grants_json))

    cur.execute("SELECT id FROM pubs WHERE pmid = ? LIMIT 1", (rec["pmid"],))
    pub_id = int(cur.fetchone()[0])

    if project_id is not None:
        cur.execute("""
            INSERT OR IGNORE INTO project_pub_relation(project_id, pub_id)
            VALUES(?, ?)
        """, (project_id, pub_id))

    process_authors_from_publication(cxn, pub_id, authors_json)
    
    return pub_id

# ---------- Temporal Metadata ----------

def get_current_timestamp() -> str:
    """Return current timestamp in ISO format for fetched_at."""
    return datetime.now().isoformat()


def compute_is_active(fetched_at: str, years: int = ACTIVE_YEARS) -> int:
    """Compute is_active based on fetched_at timestamp."""
    if not fetched_at:
        return 1
    try:
        fetch_dt = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        cutoff = datetime.now() - timedelta(days=years * 365)
        return 1 if fetch_dt >= cutoff else 0
    except (ValueError, TypeError):
        return 1


def refresh_is_active(cxn: sqlite3.Connection, years: int = ACTIVE_YEARS) -> Dict[str, int]:
    """Update is_active flag for all tables based on fetched_at timestamp."""
    cur = cxn.cursor()
    cutoff = (datetime.now() - timedelta(days=years * 365)).isoformat()
    results = {}

    for table in ["people", "pubs", "grants_core", "grants_opportunity"]:
        try:
            cur.execute(f"UPDATE {table} SET is_active = 0 WHERE fetched_at < ?", (cutoff,))
            cur.execute(f"UPDATE {table} SET is_active = 1 WHERE fetched_at >= ?", (cutoff,))
            results[table] = cur.rowcount
        except sqlite3.OperationalError:
            results[table] = -1
    cxn.commit()
    return results


# ---------- Validation ----------

def validate_author_in_publication(
    author_name: str,
    pub_authors: List[Dict[str, str]],
    threshold: float = 0.8
) -> Tuple[bool, Optional[Dict]]:
    """Validate that author name appears in publication authors.
    
    Returns:
        (is_valid, matched_author_dict or None)
    """
    if not author_name or not pub_authors:
        return False, None

    author_lower = author_name.lower().strip()
    author_parts = set(author_lower.split())

    for author in pub_authors:
        if not isinstance(author, dict):
            continue
        full = f"{author.get('fore', '')} {author.get('last', '')}".lower().strip()
        full_parts = set(full.split())

        if author_lower == full:
            return True, author
        if author_parts & full_parts:
            overlap = len(author_parts & full_parts) / max(len(author_parts), 1)
            if overlap >= threshold:
                return True, author
        last_match = author.get("last", "").lower() == author_lower.split()[-1] if author_lower else False
        if last_match:
            return True, author

    return False, None


def check_duplicate_pmid(cxn: sqlite3.Connection, pmid: str) -> Optional[int]:
    """Check if PMID already exists in database."""
    cur = cxn.cursor()
    cur.execute("SELECT id FROM pubs WHERE pmid = ? LIMIT 1", (pmid,))
    row = cur.fetchone()
    return row[0] if row else None


def check_duplicate_grant(cxn: sqlite3.Connection, core_project_num: str) -> Optional[int]:
    """Check if grant core_project_num already exists."""
    cur = cxn.cursor()
    cur.execute("SELECT id FROM grants_core WHERE core_project_num = ? LIMIT 1", (core_project_num,))
    row = cur.fetchone()
    return row[0] if row else None


def check_duplicate_opportunity(cxn: sqlite3.Connection, grantsgov_id: str) -> Optional[int]:
    """Check if grants.gov opportunity already exists."""
    cur = cxn.cursor()
    cur.execute("SELECT id FROM grants_opportunity WHERE grantsgov_id = ? LIMIT 1", (grantsgov_id,))
    row = cur.fetchone()
    return row[0] if row else None


# ---------- NIH Fetched Data ----------