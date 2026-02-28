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

#### Direct Database Loading
```bash
# Load directly into database (recommended)
python etl/grantsgov.py \
  --keyword "health research" \
  --statuses "posted|forecasted" \
  --rows 20 \
  --pages 1 \
  --details \
  --load-db

# Or load from previously saved JSON (no fetch)
python etl/grantsgov.py --load-from-json etl/grants.json --load-db
```

### Query Grants Data

```bash
# View summary statistics
python tests/query_grants_opportunity.py --stats

# Query opportunities with filters
python tests/query_grants_opportunity.py \
  --status "posted" \
  --agency "NIH" \
  --keyword "health" \
  --limit 5

# View all recent opportunities
python tests/query_grants_opportunity.py --limit 10
```

### Available Data Fields

The grants opportunity database captures comprehensive information:

**Basic Fields:**
- Opportunity ID, number, title
- Agency information (code, name)
- Status (posted, forecasted, closed, archived)
- Dates (open, close, post, archive)
- Document type

**Detailed Fields (with --details flag):**
- Full description/abstract
- Award amounts (ceiling, floor)
- Cost sharing requirements
- Applicant eligibility requirements
- Agency contact information (name, phone, email)
- Funding description links
- Revision and metadata

**Categorical Data:**
- Funding instruments (Grant, Cooperative Agreement, etc.)
- Funding activity categories (Health, Education, etc.)
- Applicant types (Universities, Non-profits, etc.)
- CFDA numbers and program titles