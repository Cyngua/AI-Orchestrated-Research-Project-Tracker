"""
Query and explore collaboration data (PI-coauthor network).

Example usages:

  # Basic sample (top 10 PIs by number of collaborations)
  python tests/query_collaborations.py --db arcc.db --summary

  # Show all collaborators for a specific PI (by name)
  python tests/query_collaborations.py --db arcc.db --pi "Jiangbing Zhou"

  # Show all PIs this collaborator has worked with
  python tests/query_collaborations.py --db arcc.db --collaborator "Sheth, Kevin N"

  # Raw dump of first N rows from collaborations table
  python tests/query_collaborations.py --db arcc.db --limit 20
"""

import argparse
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Tuple


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def print_rows(title: str, rows: List[sqlite3.Row]) -> None:
    print(f"\n== {title} ==")
    if not rows:
        print("(no rows)")
        return
    cols = rows[0].keys()
    # simple tabular display
    widths = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in cols}
    header = " | ".join(c.ljust(widths[c]) for c in cols)
    print(header)
    print("-" * len(header))
    for r in rows:
        print(" | ".join(str(r[c]).ljust(widths[c]) for c in cols))


def show_summary(conn: sqlite3.Connection, limit: int = 10) -> None:
    cur = conn.cursor()

    # Global counts
    total = cur.execute("SELECT COUNT(*) FROM collaborations").fetchone()[0]
    distinct_pis = cur.execute(
        "SELECT COUNT(DISTINCT person_id) FROM collaborations"
    ).fetchone()[0]
    distinct_collabs = cur.execute(
        '''
        SELECT COUNT(*) 
        FROM (SELECT DISTINCT last_name, first_name FROM collaborations) AS distinct_collabs
        '''
    ).fetchone()[0]

    print("\n================ COLLABORATIONS SUMMARY ================")
    print(f"rows in collaborations:        {total}")
    print(f"distinct PIs (person_id):      {distinct_pis}")
    print(f"distinct collaborators (name): {distinct_collabs}")

    # Top PIs by number of collaborations
    q_pis = """
        SELECT c.person_id,
               COALESCE(p.full_name, p.first_name || ' ' || p.last_name) AS pi_name,
               COUNT(*) AS n_collabs
        FROM collaborations c
        JOIN people p ON p.id = c.person_id
        GROUP BY c.person_id
        ORDER BY n_collabs DESC
        LIMIT ?
    """
    rows = cur.execute(q_pis, (limit,)).fetchall()
    print_rows(f"Top {limit} PIs by number of collaborations", rows)

    # Top collaborator names across all PIs
    q_collabs = """
        SELECT last_name, first_name, COUNT(*) AS n_appearances
        FROM collaborations
        GROUP BY last_name, first_name
        ORDER BY n_appearances DESC
        LIMIT ?
    """
    rows = cur.execute(q_collabs, (limit,)).fetchall()
    print_rows(f"Top {limit} collaborators across all PIs", rows)


def find_pi_id_by_name(conn: sqlite3.Connection, name: str) -> Tuple[int, str] | Tuple[None, None]:
    """
    Resolve a PI by name.
    Accepts either 'First Last' or 'Last, First' and matches against
    full_name and first_name||' '||last_name.
    """
    cur = conn.cursor()
    name = name.strip()
    # Try exact full-name match first
    row = cur.execute(
        """
        SELECT id,
               COALESCE(full_name, first_name || ' ' || last_name) AS name
        FROM people
        WHERE role='PI'
          AND (full_name = ? OR (first_name || ' ' || last_name) = ?)
        ORDER BY id
        LIMIT 1
        """,
        (name, name),
    ).fetchone()
    if row:
        return int(row["id"]), row["name"]

    # Fallback: case-insensitive contains on full_name
    row = cur.execute(
        """
        SELECT id,
               COALESCE(full_name, first_name || ' ' || last_name) AS name
        FROM people
        WHERE role='PI'
          AND LOWER(COALESCE(full_name, first_name || ' ' || last_name)) LIKE ?
        ORDER BY id
        LIMIT 1
        """,
        (f"%{name.lower()}%",),
    ).fetchone()

    if row:
        return int(row["id"]), row["name"]

    return None, None


def query_for_pi(conn: sqlite3.Connection, pi_name: str, limit: int = 20) -> None:
    pi_id, resolved_name = find_pi_id_by_name(conn, pi_name)
    if not pi_id:
        print(f"[WARN] Could not resolve PI name: {pi_name!r}")
        return

    print(f"PI: {resolved_name} (id={pi_id})")

    q = """
        SELECT c.last_name, c.first_name, c.affiliation,
               COUNT(DISTINCT c.pub_id) AS n_pubs
        FROM collaborations c
        WHERE c.person_id = ?
        GROUP BY c.last_name, c.first_name, c.affiliation
        ORDER BY n_pubs DESC, c.last_name, c.first_name
        LIMIT ?
    """
    rows = conn.execute(q, (pi_id, limit)).fetchall()
    print_rows(f"Top {limit} collaborators for this PI", rows)

    # Optionally show a few paper titles for the top collaborator
    if rows:
        top = rows[0]
        last, first = top["last_name"], top["first_name"]
        q_titles = """
            SELECT pb.title
            FROM collaborations c
            JOIN pubs pb ON pb.id = c.pub_id
            WHERE c.person_id = ?
              AND c.last_name = ?
              AND c.first_name = ?
            ORDER BY pb.year DESC, pb.id DESC
            LIMIT 5
        """
        t_rows = conn.execute(q_titles, (pi_id, last, first)).fetchall()
        print_rows(f"Sample papers with top collaborator: {first} {last}", t_rows)


def query_for_collaborator(conn: sqlite3.Connection, collab_name: str, limit: int = 20) -> None:
    """
    Show which PIs a given collaborator has worked with.
    Accepts 'Last, First' or 'First Last' and matches against last_name / first_name.
    """
    collab_name = collab_name.strip()
    last = first = ""
    if "," in collab_name:
        parts = [p.strip() for p in collab_name.split(",", 1)]
        last, first = parts[0], parts[1]
    else:
        parts = collab_name.split()
        if len(parts) >= 2:
            first = " ".join(parts[:-1])
            last = parts[-1]
        else:
            last = collab_name

    cur = conn.cursor()
    q = """
        SELECT c.person_id,
               COALESCE(p.full_name, p.first_name || ' ' || p.last_name) AS pi_name,
               COUNT(DISTINCT c.pub_id) AS n_pubs
        FROM collaborations c
        JOIN people p ON p.id = c.person_id
        WHERE c.last_name = ?
          AND (c.first_name = ? OR ? = '')
        GROUP BY c.person_id
        ORDER BY n_pubs DESC
        LIMIT ?
    """
    rows = cur.execute(q, (last, first, first, limit)).fetchall()
    label = f"{first} {last}".strip()
    print_rows(f"Top {limit} PIs for collaborator {label!r}", rows)


def dump_raw(conn: sqlite3.Connection, limit: int = 20) -> None:
    rows = conn.execute(
        """
        SELECT c.person_id,
               COALESCE(p.full_name, p.first_name || ' ' || p.last_name) AS pi_name,
               c.pub_id,
               c.last_name,
               c.first_name,
               c.affiliation
        FROM collaborations c
        JOIN people p ON p.id = c.person_id
        ORDER BY c.person_id, c.pub_id
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    print_rows(f"First {limit} rows from collaborations (joined with people)", rows)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Query collaborations (PI–coauthor) data.")
    ap.add_argument("--db", default="arcc.db", help="Path to SQLite DB (default: arcc.db)")
    ap.add_argument("--summary", action="store_true", help="Show summary statistics and top PIs/collaborators")
    ap.add_argument("--pi", help="Filter by PI name (e.g., 'Jiangbing Zhou')")
    ap.add_argument("--collaborator", help="Filter by collaborator name (e.g., 'Han, Kenneth')")
    ap.add_argument("--limit", type=int, default=20, help="Row or result limit (default: 20)")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    db_path = args.db
    if not Path(db_path).exists():
        print(f"[ERROR] Database not found: {db_path}")
        return

    conn = connect(db_path)
    try:
        if args.summary:
            show_summary(conn, limit=args.limit)
        if args.pi:
            query_for_pi(conn, args.pi, limit=args.limit)
        if args.collaborator:
            query_for_collaborator(conn, args.collaborator, limit=args.limit)
        if not (args.summary or args.pi or args.collaborator):
            # default: show raw sample
            dump_raw(conn, limit=args.limit)
    finally:
        conn.close()


if __name__ == "__main__":
    main()

