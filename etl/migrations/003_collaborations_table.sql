-- Migration: Add collaborations table (co-authors per PI per publication)
-- Run: sqlite3 arcc.db < etl/migrations/003_collaborations_table.sql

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
