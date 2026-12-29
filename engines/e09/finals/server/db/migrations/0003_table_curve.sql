-- The finished (or interrupted) result of a kind='table_curve' job: efficiency against cutting-table length, as the JSON the web app reads (state.curve).
CREATE TABLE job_curves (
  job_id     TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  curve_blob BLOB NOT NULL,
  updated_at REAL NOT NULL
);
