# ETL

## Database Schema
Originally Proposed Version:
* projects(project_id, title, abstract, pi, cois, keywords, stage, start_date, end_date, source, created_at, updated_at)
* people(person_id, name, affiliation, email, orcid, role) 
* pubs(pub_id, project_id, pmid, title, journal, year, authors_json) 
* grants(grant_id, project_id, agency, mechanism, url, deadline, fit_score, notes)
* links(link_id, project_id, type, url) 
* tags(project_id, tag)
* Indexes: projects(title), pubs(pmid), grants(deadline), tags(tag)

Newest Version (Feb 25):
[unified_schema.sql](../unified_schema.sql)

## Project Tracker Main Database Setup (SQLite)

This project uses SQLite for a unified database (`arcc.db`).

**Create the DB:**
```bash
sqlite3 arcc.db < etl/unified_schema.sql
# or
cd etl
python init_db.py

# inspect db (run from project root)
sqlite3 arcc.db ".tables"
sqlite3 arcc.db "SELECT * FROM projects LIMIT 5;"
```

## Pipeline

Run multiple data sources in one command. Use flags or `--sources` to select what to fetch:

```bash
# Fetch only grants opportunities (quick update)
python etl/pipeline.py --grantsgov

# Fetch pubmed + grantsgov
python etl/pipeline.py --pubmed --grantsgov

# Fetch all (honors PIPELINE_FETCH_* env toggles)
python etl/pipeline.py --all
```

**Configuration:** `config/pipeline_config.py` defines default params. Env vars `PIPELINE_FETCH_PUBMED`, `PIPELINE_FETCH_NIH`, `PIPELINE_FETCH_GRANTSGOV` (true/false) control which sources run with `--all`.

### Project Generation

Projects are generated from two sources:

1. **Publications (auto)**: After a PubMed fetch, publications are automatically converted to **inactive** projects. Each publication becomes a project with its authors linked.

2. **Synthetic Projects (on-demand)**: Generate ongoing projects based on PI research focus. Uses medical keywords from publications to create realistic project titles.

```bash
# Auto: runs after --pubmed fetch (unless --skip-auto-projects)
python etl/pipeline.py --pubmed

# Skip auto conversion
python etl/pipeline.py --pubmed --skip-auto-projects

# Manual: just convert pubs to projects
python etl/pipeline.py --projects-from-pubs

# On-demand: generate synthetic ongoing projects
python etl/pipeline.py --synthetic --num-per-pi 5

# Standalone script
python etl/generate_projects.py --from-pubs --db arcc.db
python etl/generate_projects.py --synthetic --num-per-pi 3 --db arcc.db
```

**Project statuses:**
- `inactive`: From publications (completed research)
- `idea`, `planning`, `data-collection`, `analysis`, `manuscript`, `submitted`: Synthetic ongoing projects

### Temporal Metadata & Data Freshness

All fetched data includes temporal tracking:
- `fetched_at`: Timestamp when the record was fetched/updated
- `is_active`: Soft label (1=active, 0=stale) based on 3-year rule

```bash
# Refresh is_active flags for all tables (marks data older than 3 years as inactive)
python etl/pipeline.py --refresh-is-active

# Custom threshold (e.g., 5 years)
python etl/pipeline.py --refresh-is-active --active-years 5
```

**Data Validation:**
- **Duplicates**: UPSERT patterns prevent duplicate records (based on PMID, grant number, etc.)
- **Author matching**: PubMed publications are validated to ensure the faculty member appears in the author list

### Collaborations Table

Co-authors from each publication (`authors_json`) are stored in `collaborations`:
- `person_id`: PI in `people` table
- `pub_id`: publication in `pubs` table
- `last_name`, `first_name`, `affiliation`: collaborator info from the publication

New PubMed loads populate this table automatically. To backfill from existing data:
```python
from etl.pubmed_helper import connect_db, backfill_collaborations
conn = connect_db("arcc.db")
n = backfill_collaborations(conn)
print(f"Inserted {n} collaboration rows")
conn.close()
```

### Migrations (Existing Databases)

Run as needed for an existing `arcc.db`:
```bash
sqlite3 arcc.db < etl/migrations/002_add_temporal_metadata.sql   # fetched_at, is_active
sqlite3 arcc.db < etl/migrations/003_collaborations_table.sql    # collaborations table
```

---

## Grants.gov Data

Grants.gov opportunities and search metadata are stored in the same `arcc.db` database (tables: `grants_opportunity`, `grants_search_queries`). Only **posted** and **forecasted** opportunities are stored (closed/archived are skipped on load).

### Fetch and Load Grants Data

The `grantsgov.py` script can fetch grants.gov opportunities and optionally load them directly into the database:

```bash
# Basic search - saves to JSON file
cd -
python etl/grantsgov.py \
  --keyword "vascular OR aneurysm OR carotid OR peripheral arterial disease" \
  --statuses "posted|forecasted" \
  --rows 50 \
  --pages 2 \
  -o data/sample_data/grantsgov_health_vascular.json

# With ALN filter
python etl/grantsgov.py \
  --keyword "abdominal aortic aneurysm OR peripheral arterial disease" \
  --aln 93.837 \
  --statuses "posted|forecasted" \
  --rows 10 \
  -o data/sample_data/grantsgov_aaa_pad_nih.json
```

#### Fetch Detailed Information
```bash
python etl/grantsgov.py \
  --keyword "vascular OR aneurysm OR carotid OR peripheral arterial disease" \
  --statuses "posted|forecasted" \
  --rows 50 \
  --pages 2 \
  --details \
  -o data/sample_data/grantsgov_health_vascular_details.json
```