CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  profile_key TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf TEXT NOT NULL,
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
  key TEXT PRIMARY KEY,
  kind TEXT NOT NULL,               -- feed | api | email
  label TEXT,
  last_run_at TEXT,
  last_ok_at TEXT,
  last_error TEXT,
  last_fetched INTEGER DEFAULT 0,
  last_new INTEGER DEFAULT 0,
  total_jobs INTEGER DEFAULT 0,
  consecutive_failures INTEGER DEFAULT 0,
  health TEXT DEFAULT 'never_run',  -- never_run | ok | empty | error | parser_zero
  note TEXT
);

CREATE TABLE IF NOT EXISTS source_runs (
  id INTEGER PRIMARY KEY,
  source_key TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  fetched INTEGER DEFAULT 0,
  new INTEGER DEFAULT 0,
  error TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_source ON source_runs(source_key, started_at);

CREATE TABLE IF NOT EXISTS emails (
  id INTEGER PRIMARY KEY,
  message_id TEXT UNIQUE,
  folder TEXT,
  imap_uid INTEGER,
  profile_key TEXT,
  sender TEXT,
  subject TEXT,
  received_at TEXT,
  parser TEXT,
  is_alert INTEGER DEFAULT 1,
  link_count INTEGER DEFAULT 0,
  jobs_extracted INTEGER DEFAULT 0,
  health_flag TEXT,
  raw_path TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  canonical_key TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL,
  company TEXT,
  company_norm TEXT,
  location_raw TEXT,
  city TEXT,
  country TEXT,
  market TEXT,
  work_mode TEXT,                   -- remote | hybrid | onsite
  remote_region TEXT,
  description TEXT,
  url TEXT,
  posted_at TEXT,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  salary_text TEXT,
  salary_min REAL,
  salary_max REAL,
  currency TEXT,
  period TEXT,
  tags TEXT,
  thin_data INTEGER DEFAULT 0,
  evaluated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_company_city ON jobs(company_norm, city);
CREATE INDEX IF NOT EXISTS idx_jobs_evaluated ON jobs(evaluated_at);

CREATE TABLE IF NOT EXISTS job_sightings (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  source_key TEXT NOT NULL,
  email_id INTEGER REFERENCES emails(id) ON DELETE SET NULL,
  external_id TEXT NOT NULL,
  url TEXT,
  hint_profile TEXT,
  seen_at TEXT NOT NULL,
  UNIQUE(source_key, external_id)
);
CREATE INDEX IF NOT EXISTS idx_sightings_job ON job_sightings(job_id);

CREATE TABLE IF NOT EXISTS evaluations (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  profile_key TEXT NOT NULL,
  track TEXT NOT NULL,
  inbox TEXT NOT NULL,              -- remote | onsite
  status TEXT NOT NULL,             -- pass | drop | group
  rule_reasons TEXT,                -- JSON list
  rule_score INTEGER DEFAULT 0,
  role_family TEXT,
  ai_status TEXT DEFAULT 'none',    -- none | pending | ok | failed | skipped_thin | skipped_low
  ai_score INTEGER,
  final_score INTEGER DEFAULT 0,
  remote_eligible TEXT,
  seniority_match TEXT,
  below_minimum INTEGER DEFAULT 0,
  gap_pct REAL,
  visa_flags TEXT,                  -- JSON list
  reason TEXT,
  red_flags TEXT,                   -- JSON list
  best_cv_version TEXT,
  hidden INTEGER DEFAULT 0,
  hidden_reason TEXT,
  user_hidden INTEGER DEFAULT 0,
  group_key TEXT,
  group_match TEXT,                 -- exact | possible
  group_decision TEXT,              -- NULL | can_apply | skip
  digested_at TEXT,
  created_at TEXT NOT NULL,
  graded_at TEXT,
  UNIQUE(job_id, profile_key, track)
);
CREATE INDEX IF NOT EXISTS idx_eval_inbox ON evaluations(profile_key, inbox, status, final_score);

CREATE TABLE IF NOT EXISTS ai_calls (
  id INTEGER PRIMARY KEY,
  evaluation_id INTEGER REFERENCES evaluations(id) ON DELETE SET NULL,
  model TEXT,
  prompt_tokens INTEGER DEFAULT 0,
  completion_tokens INTEGER DEFAULT 0,
  est_cost_usd REAL DEFAULT 0,
  latency_ms INTEGER,
  status TEXT,                      -- ok | invalid_json | http_error
  attempt INTEGER DEFAULT 1,
  error TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_calls_created ON ai_calls(created_at);

CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY,
  evaluation_id INTEGER NOT NULL REFERENCES evaluations(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  vote INTEGER NOT NULL,            -- 1 | -1
  created_at TEXT NOT NULL,
  UNIQUE(evaluation_id, user_id)
);

CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY,
  job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  profile_key TEXT NOT NULL,
  track TEXT DEFAULT 'career',
  title TEXT NOT NULL,
  company TEXT,
  location TEXT,
  url TEXT,
  stage TEXT NOT NULL DEFAULT 'saved',
  date_applied TEXT,
  follow_up_date TEXT,
  cv_version TEXT,
  contact_person TEXT,
  salary_posted TEXT,
  notes TEXT,
  source_label TEXT,
  created_by INTEGER,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_app_profile ON applications(profile_key, stage);

CREATE TABLE IF NOT EXISTS application_events (
  id INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  from_stage TEXT,
  to_stage TEXT NOT NULL,
  at TEXT NOT NULL,
  user_id INTEGER
);

CREATE TABLE IF NOT EXISTS company_overrides (
  group_key TEXT NOT NULL,
  company_norm TEXT NOT NULL,
  decision TEXT NOT NULL,           -- not_member
  created_at TEXT NOT NULL,
  PRIMARY KEY (group_key, company_norm)
);

CREATE TABLE IF NOT EXISTS digests (
  id INTEGER PRIMARY KEY,
  profile_key TEXT NOT NULL,
  sent_at TEXT NOT NULL,
  kind TEXT NOT NULL,               -- daily | weekly_nothing | alert
  item_count INTEGER DEFAULT 0,
  ok INTEGER DEFAULT 1,
  error TEXT
);

CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY,
  value TEXT
);
