"""Numbered schema steps (migrations/NNNN_name.sql), each applied in one transaction, recorded in schema_version.
A backup of the file is taken before anything changes. A file written by a newer program is refused, not touched."""

from __future__ import annotations
import logging, re, sqlite3, time
from pathlib import Path
from . import codec

log = logging.getLogger("cutplan.db")
STEPS_DIR = Path(__file__).parent / "migrations"


class SchemaTooNew(Exception):
    def __init__(self, found: int, known: int):
        super().__init__(
            f"Tệp dữ liệu có phiên bản {found}, mới hơn phiên bản {known} mà chương trình này hiểu. "
            f"Hãy dùng bản chương trình mới hơn hoặc một thư mục dữ liệu khác (CUTPLAN_DATA_DIR). Tệp chưa bị thay đổi."
        )
        self.found, self.known = found, known


def steps() -> list[tuple[int, str, str]]:
    """[(version, name, sql)] in order."""
    out = []
    for f in sorted(STEPS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql")):
        out.append((int(f.name[:4]), f.stem[5:], f.read_text(encoding="utf-8")))
    return out


def latest_version() -> int:
    return steps()[-1][0]


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def current_version(conn) -> int:
    if "schema_version" not in _tables(conn):
        return 0
    return conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]


def _statements(sql: str) -> list[str]:
    """Split a migration file into statements (the files contain no triggers or semicolons inside strings)."""
    lines = [re.sub(r"--.*$", "", line) for line in sql.splitlines()]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def run(conn: sqlite3.Connection, path: Path):
    version = current_version(conn)
    known = latest_version()
    if version > known:
        raise SchemaTooNew(version, known)
    legacy = version == 0 and "jobs" in _tables(conn)  # the first release: a single `jobs` table, no version table
    if version == known:
        return
    if version > 0 or legacy:
        _backup_before(conn, path, version)
    for number, name, sql in steps():
        if number <= version:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            if number == 1:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at REAL NOT NULL)"
                )
                if legacy:
                    conn.execute("ALTER TABLE jobs RENAME TO legacy_jobs")
                    conn.execute("DROP INDEX IF EXISTS jobs_created")
            for statement in _statements(sql):
                conn.execute(statement)
            if number == 2 and "legacy_jobs" in _tables(conn):
                import_legacy_jobs(conn)
            conn.execute(
                "INSERT INTO schema_version (version, name, applied_at) VALUES (?,?,?)", (number, name, time.time())
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            log.error("migration %04d_%s failed and was rolled back; the file is unchanged", number, name)
            raise
        log.info("database migrated to version %d (%s)", number, name)


def _backup_before(conn, path: Path, version: int):
    target = path.with_name(f"{path.name}.before-v{version}-{time.strftime('%Y%m%d-%H%M%S')}")
    dst = sqlite3.connect(target)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    log.info("backup before migration: %s", target.name)


def import_legacy_jobs(conn: sqlite3.Connection):
    """Copy the first release's jobs into the new tables, under one workspace nobody holds a cookie for (results are kept, not exposed)."""
    from .jobs_repo import insert_finished_job

    now = time.time()
    conn.execute(
        "INSERT INTO workspaces (token_hash, created_at, last_seen) VALUES (?,?,?)",
        (codec.digest(f"legacy-{now}"), now, now),
    )
    workspace = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    kept = skipped = 0
    for row in conn.execute("SELECT id, request, state, created_at FROM legacy_jobs ORDER BY created_at").fetchall():
        try:
            import json

            insert_finished_job(
                conn, workspace, json.loads(row["request"]), json.loads(row["state"]), row["created_at"]
            )
            kept += 1
        except Exception as e:  # one bad old row must not block the upgrade
            skipped += 1
            log.warning("legacy job %s not imported: %s", row["id"], e)
    conn.execute("DROP TABLE legacy_jobs")
    log.info("imported %d job(s) from the old database (%d skipped)", kept, skipped)
