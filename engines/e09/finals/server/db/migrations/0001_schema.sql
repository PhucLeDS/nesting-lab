-- Normalised where it is queried (orders, jobs, plans, marker sizes, spreads); blobs where it is only read whole (input, placements, log).
-- Public ids: jobs.id is the 12-hex id the web app already uses. Everything else is internal.

CREATE TABLE workspaces (
  id         INTEGER PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,              -- sha256 of the cookie token; the token itself is never stored
  created_at REAL NOT NULL,
  last_seen  REAL NOT NULL
);

CREATE TABLE orders (
  id           INTEGER PRIMARY KEY,
  workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  name         TEXT NOT NULL DEFAULT '',
  cloth_width  REAL NOT NULL CHECK (cloth_width > 0),
  input_blob   BLOB NOT NULL,                   -- the exam input JSON, compressed
  content_hash TEXT NOT NULL,
  created_at   REAL NOT NULL,
  last_used    REAL NOT NULL,
  UNIQUE (workspace_id, content_hash)
);
CREATE INDEX orders_by_workspace ON orders (workspace_id, last_used DESC);

CREATE TABLE order_quantities (
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  size     TEXT NOT NULL CHECK (size IN ('S','M','L','XL')),
  quantity INTEGER NOT NULL CHECK (quantity >= 0),
  PRIMARY KEY (order_id, size)
) WITHOUT ROWID;

CREATE TABLE jobs (
  id            TEXT PRIMARY KEY,
  workspace_id  INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  order_id      INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  parent_job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
  name          TEXT NOT NULL DEFAULT '',
  kind          TEXT NOT NULL CHECK (kind IN ('plan','marker','renest','table_curve')),
  status        TEXT NOT NULL CHECK (status IN ('queued','running','done','error','infeasible')),
  outcome       TEXT CHECK (outcome IS NULL OR outcome IN ('completed','stopped','cancelled','interrupted')),
  mode          TEXT NOT NULL CHECK (mode IN ('one_way','per_set','free')),
  max_layers    INTEGER CHECK (max_layers IS NULL OR max_layers > 0),
  max_sets      INTEGER CHECK (max_sets IS NULL OR max_sets > 0),
  max_length    REAL    CHECK (max_length IS NULL OR max_length > 0),
  time_budget_s REAL NOT NULL CHECK (time_budget_s > 0),
  cores         INTEGER NOT NULL CHECK (cores > 0),
  seed          INTEGER,                        -- NULL: the run is not seeded
  app_version   TEXT NOT NULL,
  engine_version TEXT,
  created_at    REAL NOT NULL,
  started_at    REAL,
  finished_at   REAL,
  elapsed_s     REAL NOT NULL DEFAULT 0 CHECK (elapsed_s >= 0),
  phase         TEXT NOT NULL DEFAULT '',
  error         TEXT,
  interrupted   INTEGER NOT NULL DEFAULT 0 CHECK (interrupted IN (0,1)),
  trace_blob    BLOB,
  log_blob      BLOB,
  mixes_blob    BLOB,
  preview_blob  BLOB,                           -- best layout so far, saved while running; used to recover after a crash
  request_blob  BLOB NOT NULL                   -- the request without its input (counts, placements, locked, piece_rot, ...)
);
CREATE INDEX jobs_by_workspace ON jobs (workspace_id, created_at DESC);
CREATE INDEX jobs_by_order     ON jobs (order_id, created_at DESC);
CREATE INDEX jobs_by_status    ON jobs (status) WHERE status IN ('queued','running');
CREATE INDEX jobs_by_parent    ON jobs (parent_job_id) WHERE parent_job_id IS NOT NULL;

CREATE TABLE plans (
  id             INTEGER PRIMARY KEY,
  job_id         TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  code           TEXT NOT NULL,                 -- P1.. (algorithm), M1, R1, V1.. (edited versions)
  rank           INTEGER NOT NULL,              -- order inside the job: algorithm plans 0.., edited 100..
  name           TEXT NOT NULL,
  description    TEXT NOT NULL DEFAULT '',
  recommended    INTEGER NOT NULL CHECK (recommended IN (0,1)),
  source         TEXT NOT NULL CHECK (source IN ('algorithm','edited')),
  parent_plan_id INTEGER REFERENCES plans(id) ON DELETE SET NULL,
  valid          INTEGER NOT NULL CHECK (valid IN (0,1)),
  n_markers      INTEGER NOT NULL CHECK (n_markers > 0),
  n_spreads      INTEGER NOT NULL CHECK (n_spreads > 0),
  total_fabric_m REAL NOT NULL CHECK (total_fabric_m > 0),
  efficiency     REAL NOT NULL CHECK (efficiency BETWEEN 0 AND 101),
  consumption_avg_m REAL NOT NULL CHECK (consumption_avg_m >= 0),
  consumption_by_size TEXT NOT NULL,            -- {"S": m, ...} as JSON text
  waste_m        REAL NOT NULL,
  time_min       REAL NOT NULL CHECK (time_min >= 0),
  meta           TEXT NOT NULL,                 -- JSON: suggested, suggested_source, validation
  note           TEXT NOT NULL DEFAULT '',
  share_hash     TEXT UNIQUE,                   -- sha256 of the read-only link token, NULL = not shared
  created_at     REAL NOT NULL,
  UNIQUE (job_id, code)
);
CREATE INDEX plans_by_job ON plans (job_id, rank);

CREATE TABLE markers (
  id         INTEGER PRIMARY KEY,
  plan_id    INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  number     INTEGER NOT NULL CHECK (number > 0),
  layers     INTEGER NOT NULL CHECK (layers > 0),
  length_mm  REAL NOT NULL CHECK (length_mm > 0),
  efficiency REAL NOT NULL CHECK (efficiency BETWEEN 0 AND 101),
  placements_blob BLOB NOT NULL,
  UNIQUE (plan_id, number)
);

CREATE TABLE marker_sets (
  marker_id INTEGER NOT NULL REFERENCES markers(id) ON DELETE CASCADE,
  size      TEXT NOT NULL CHECK (size IN ('S','M','L','XL')),
  sets      INTEGER NOT NULL CHECK (sets >= 0),
  PRIMARY KEY (marker_id, size)
) WITHOUT ROWID;

CREATE TABLE spreads (
  marker_id INTEGER NOT NULL REFERENCES markers(id) ON DELETE CASCADE,
  number    INTEGER NOT NULL CHECK (number > 0),
  layers    INTEGER NOT NULL CHECK (layers > 0),
  PRIMARY KEY (marker_id, number)
) WITHOUT ROWID;
