-- =============================================================================
-- ARCC Unified Schema
-- =============================================================================
-- Single database for: tracker (people, projects, pubs, NIH grants) + grants.gov
-- =============================================================================

PRAGMA foreign_keys = ON;

-- =============================================================================
-- People
-- =============================================================================
CREATE TABLE IF NOT EXISTS people (
  id           INTEGER PRIMARY KEY,
  first_name   TEXT,
  last_name    TEXT,
  middle_name  TEXT,
  full_name    TEXT,
  affiliation  TEXT,
  email        TEXT,
  orcid        TEXT,
  role         TEXT,
  fetched_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
  is_active    INTEGER DEFAULT 1 CHECK (is_active IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_people_last_first ON people(last_name, first_name);
CREATE INDEX IF NOT EXISTS idx_people_is_active ON people(is_active);

-- =============================================================================
-- Projects
-- =============================================================================
CREATE TABLE IF NOT EXISTS projects (
  id           INTEGER PRIMARY KEY,
  title        TEXT NOT NULL,
  abstract     TEXT,
  cois         TEXT,
  stage        TEXT NOT NULL DEFAULT 'idea'
               CHECK (stage IN ('idea', 'planning', 'data-collection', 'analysis', 'manuscript', 'submitted', 'funded', 'inactive')),
  start_date   DATE,
  end_date     DATE,
  source       TEXT,     -- 'pubmed','reporter','grants.gov','manual','synthetic'
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,

  -- AI-generated fields (cached outputs)
  ai_summary              TEXT,
  ai_keywords             TEXT,       -- JSON array stored as text
  ai_stage_guess          TEXT,
  ai_suggested_mechanisms TEXT,       -- JSON array stored as text
  ai_generated_at         DATETIME,
  ai_manual_override      BOOLEAN DEFAULT 0
);

DROP TRIGGER IF EXISTS trg_projects_updated_at;
CREATE TRIGGER trg_projects_updated_at
AFTER UPDATE ON projects
FOR EACH ROW
WHEN NEW.updated_at = OLD.updated_at
BEGIN
  UPDATE projects SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
END;

CREATE INDEX IF NOT EXISTS idx_projects_title ON projects(title);
CREATE INDEX IF NOT EXISTS idx_projects_stage ON projects(stage);
CREATE INDEX IF NOT EXISTS idx_projects_ai_generated ON projects(ai_generated_at);

-- People-Projects (many to many)
CREATE TABLE IF NOT EXISTS people_project_relation (
  person_id  INTEGER NOT NULL REFERENCES people(id)   ON DELETE CASCADE,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  role       TEXT,   -- 'PI','Co-I','Contributor', etc.
  PRIMARY KEY (person_id, project_id)
);

-- Project tags
CREATE TABLE IF NOT EXISTS tags (
  id         INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  tag        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tags_project ON tags(project_id);
CREATE INDEX IF NOT EXISTS idx_tags_tag ON tags(tag);

-- =============================================================================
-- Publications (PubMed)
-- =============================================================================
CREATE TABLE IF NOT EXISTS pubs (
  id           INTEGER PRIMARY KEY,
  pmid         TEXT UNIQUE,
  title        TEXT,
  topic        TEXT,  -- abdominal aortic aneurysm, peripheral arterial disease, etc.
  abstract     TEXT,
  journal      TEXT,
  year         INTEGER,
  authors_json TEXT,
  grants_json  TEXT,
  fetched_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
  is_active    INTEGER DEFAULT 1 CHECK (is_active IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_pubs_fetched_at ON pubs(fetched_at);
CREATE INDEX IF NOT EXISTS idx_pubs_is_active ON pubs(is_active);

-- Project-Publication (many to many)
CREATE TABLE IF NOT EXISTS project_pub_relation (
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  pub_id     INTEGER NOT NULL REFERENCES pubs(id)     ON DELETE CASCADE,
  PRIMARY KEY (project_id, pub_id)
);
CREATE INDEX IF NOT EXISTS idx_project_pub_pub ON project_pub_relation(pub_id);

-- Publication topics (PubMed API)
CREATE TABLE IF NOT EXISTS topics (
  id   INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS pub_topic_relation (
  pub_id   INTEGER NOT NULL REFERENCES pubs(id)   ON DELETE CASCADE,
  topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
  PRIMARY KEY (pub_id, topic_id)
);

-- Author-Publication
CREATE TABLE IF NOT EXISTS author_pub_relation (
  person_id       INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  pub_id          INTEGER NOT NULL REFERENCES pubs(id)   ON DELETE CASCADE,
  author_position TEXT,
  PRIMARY KEY (person_id, pub_id)
);

-- Collaborations (co-authors per PI per publication, from authors_json)
CREATE TABLE IF NOT EXISTS collaborations (
  id          INTEGER PRIMARY KEY,
  person_id   INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  pub_id      INTEGER NOT NULL REFERENCES pubs(id)  ON DELETE CASCADE,
  last_name   TEXT,
  first_name  TEXT,
  affiliation TEXT,
  UNIQUE (person_id, pub_id, last_name, first_name)
);
CREATE INDEX IF NOT EXISTS idx_collaborations_person ON collaborations(person_id);
CREATE INDEX IF NOT EXISTS idx_collaborations_pub ON collaborations(pub_id);

-- =============================================================================
-- Grants (NIH RePORTER - funded awards)
-- =============================================================================
CREATE TABLE IF NOT EXISTS grants_core (
  id               INTEGER PRIMARY KEY,
  core_project_num TEXT NOT NULL UNIQUE,   -- e.g., 'K23DK128569'
  agency           TEXT NOT NULL DEFAULT 'NIH',
  organization     TEXT NOT NULL DEFAULT 'YALE UNIVERSITY',
  status           TEXT CHECK (status IN ('active','completed','pending','unknown')) DEFAULT 'unknown',
  mechanism        TEXT,                   -- R01, R21, K23, etc.
  deadline         DATE,                   -- only used for NOFOs; NULL for funded awards
  fit_score        REAL,
  notes            TEXT,
  fetched_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
  is_active        INTEGER DEFAULT 1 CHECK (is_active IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_grants_core_fetched_at ON grants_core(fetched_at);
CREATE INDEX IF NOT EXISTS idx_grants_core_is_active ON grants_core(is_active);

CREATE TABLE IF NOT EXISTS grants_fy (
  id           INTEGER PRIMARY KEY,
  grant_id     INTEGER NOT NULL REFERENCES grants_core(id) ON DELETE CASCADE,
  project_num  TEXT NOT NULL,      -- e.g., '1K23DK128569-01A1'
  fiscal_year  INTEGER NOT NULL,
  award_amount INTEGER,
  UNIQUE (grant_id, fiscal_year)
);
CREATE INDEX IF NOT EXISTS idx_grants_fy_year ON grants_fy(fiscal_year);

-- Project-Grant (many to many)
CREATE TABLE IF NOT EXISTS project_grant_relation (
  project_id INTEGER NOT NULL REFERENCES projects(id)   ON DELETE CASCADE,
  grant_id   INTEGER NOT NULL REFERENCES grants_core(id) ON DELETE CASCADE,
  role       TEXT,    -- 'primary support','supplement','related'
  source     TEXT,    -- 'manual','pubmed to reporter','reporter-only','inferred'
  notes      TEXT,
  PRIMARY KEY (project_id, grant_id)
);
CREATE INDEX IF NOT EXISTS idx_project_grant_grant ON project_grant_relation(grant_id);

-- =============================================================================
-- Grants.gov Opportunities (NOFOs)
-- =============================================================================
CREATE TABLE IF NOT EXISTS grants_opportunity (
  id                     INTEGER PRIMARY KEY,
  grantsgov_id           TEXT NOT NULL UNIQUE,               -- e.g., '356164'
  opportunity_number     TEXT,                               -- e.g., 'RFA-OH-26-002'
  title                  TEXT NOT NULL,
  agency_code            TEXT,                               -- e.g., 'HHS-CDC-HHSCDCERA'
  agency_name            TEXT,                               -- e.g., 'Centers for Disease Control...'
  opp_status             TEXT CHECK (opp_status IN ('posted','forecasted','closed','archived')),  -- only actionable for PIs
  doc_type               TEXT CHECK (doc_type IN ('synopsis','forecast','full_announcement')),
  open_date              DATE,
  close_date             DATE,
  post_date              DATE,
  archive_date           DATE,
  opportunity_category   TEXT,

  -- Detailed fields (from fetchOpportunity API)
  description            TEXT,
  award_ceiling          TEXT,       -- kept as TEXT per source
  award_floor            TEXT,
  cost_sharing           INTEGER CHECK (cost_sharing IN (0,1)),  -- 0/1 for SQLite compatibility
  applicant_eligibility  TEXT,
  agency_contact_name    TEXT,
  agency_contact_phone   TEXT,
  agency_contact_email   TEXT,
  funding_desc_link      TEXT,

  -- Metadata
  revision               INTEGER,
  listed                 TEXT,
  publisher_uid          TEXT,
  modified_comments      TEXT,

  created_at             DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at             DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  fetched_at             DATETIME DEFAULT CURRENT_TIMESTAMP,
  is_active              INTEGER DEFAULT 1 CHECK (is_active IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_grants_opportunity_fetched_at ON grants_opportunity(fetched_at);
CREATE INDEX IF NOT EXISTS idx_grants_opportunity_is_active ON grants_opportunity(is_active);

DROP TRIGGER IF EXISTS trg_grants_opportunity_updated_at;
CREATE TRIGGER trg_grants_opportunity_updated_at
AFTER UPDATE ON grants_opportunity
FOR EACH ROW
WHEN NEW.updated_at = OLD.updated_at
BEGIN
  UPDATE grants_opportunity SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
END;

CREATE INDEX IF NOT EXISTS idx_grants_opportunity_number ON grants_opportunity(opportunity_number);
CREATE INDEX IF NOT EXISTS idx_grants_opportunity_status ON grants_opportunity(opp_status);
CREATE INDEX IF NOT EXISTS idx_grants_opportunity_agency ON grants_opportunity(agency_code);
CREATE INDEX IF NOT EXISTS idx_grants_opportunity_open_date ON grants_opportunity(open_date);
CREATE INDEX IF NOT EXISTS idx_grants_opportunity_close_date ON grants_opportunity(close_date);

-- Grants.gov search query metadata
CREATE TABLE IF NOT EXISTS grants_search_queries (
  id              INTEGER PRIMARY KEY,
  keyword         TEXT NOT NULL,
  statuses        TEXT,       -- e.g., 'posted|forecasted'
  agencies        TEXT,
  category        TEXT,
  aln             TEXT,       -- ALN/CFDA filter
  rows_per_page   INTEGER,
  pages_requested INTEGER,
  start_record    INTEGER,
  total_results   INTEGER,
  search_date     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  output_file     TEXT
);
CREATE INDEX IF NOT EXISTS idx_search_queries_date ON grants_search_queries(search_date);
CREATE INDEX IF NOT EXISTS idx_search_queries_keyword ON grants_search_queries(keyword);

-- =============================================================================
-- Links (projects or grants)
-- =============================================================================
CREATE TABLE IF NOT EXISTS links (
  link_id    INTEGER PRIMARY KEY,
  project_id INTEGER REFERENCES projects(id)   ON DELETE CASCADE,
  grant_id   INTEGER REFERENCES grants_core(id) ON DELETE CASCADE,
  type       TEXT,    -- 'reporter','nofo','protocol','registry','drive','figshare', ...
  url        TEXT NOT NULL,
  CHECK (
    (project_id IS NOT NULL AND grant_id IS NULL) OR
    (project_id IS NULL AND grant_id IS NOT NULL)
  )
);
