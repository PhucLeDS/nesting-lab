-- Data step: results of the first version (one table `legacy_jobs`, renamed by the migrator) are copied into the new tables by
-- migrate.import_legacy_jobs (Python, because the old rows hold JSON). Nothing to do for a fresh database.
SELECT 1;
