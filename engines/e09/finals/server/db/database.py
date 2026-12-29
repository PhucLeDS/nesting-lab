"""The SQLite file: opening (with a damaged file set aside), pragmas, one write path, read connections, backup, check, stats.

Why SQLite: one server on one machine, one writer (the job queue runs one optimisation at a time). It ships with Python and Docker, needs no
service, and a backup is one file. Limits: a single writer (writes are short, so readers in WAL mode never wait), one machine (no replication),
no per-user permissions inside the file (the app enforces them: every query carries the workspace id).
"""

from __future__ import annotations
import logging, os, shutil, sqlite3, threading, time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from . import migrate

log = logging.getLogger("cutplan.db")
BUSY_TIMEOUT_MS = 5000


class StorageError(Exception):
    """The file cannot be written or read right now (disk full, read-only, I/O error). The app keeps computing without saving."""


class Database:
    def __init__(self, path: Path, repair: bool = True):
        """repair=False (maintenance commands): never set a file aside and never migrate; just open what is there."""
        self.path = Path(path)
        self.saved_ok = True
        self.last_error = ""
        self._write_lock = threading.RLock()
        self._local = threading.local()
        self._readers: list[sqlite3.Connection] = []
        self._closed = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if repair:
            self._set_aside_if_damaged()
        self._writer = self._connect()
        if repair:
            migrate.run(self._writer, self.path)

    # ---- connections
    def _connect(self, writer: bool = True) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        if not writer:
            conn.execute("PRAGMA query_only=ON")
            return conn  # readers only read: no pragma that could wait for a lock
        conn.execute(
            "PRAGMA auto_vacuum=INCREMENTAL"
        )  # only takes effect on a new file; lets retention give space back
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _set_aside_if_damaged(self):
        """A file that is not a database, or fails the quick check, is renamed (with its WAL files) and a fresh one is started."""
        if not self.path.exists() or self.path.stat().st_size == 0:
            return
        try:
            conn = sqlite3.connect(self.path)
            ok = conn.execute("PRAGMA quick_check").fetchone()[0]
            conn.close()
            if ok == "ok":
                return
            reason = f"quick_check: {ok}"
        except sqlite3.DatabaseError as e:
            reason = str(e)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        aside = self.path.with_name(f"{self.path.name}.damaged-{stamp}")
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(f"{self.path}{suffix}"):
                shutil.move(f"{self.path}{suffix}", f"{aside}{suffix}")
        log.error(
            "database file %s is damaged (%s); moved to %s and started a new empty database",
            self.path.name,
            reason,
            aside.name,
        )

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """A read-only connection of the calling thread. WAL: never blocked by the writer."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect(writer=False)
            self._local.conn = conn
            with self._write_lock:
                self._readers.append(conn)
        try:
            yield conn
        except sqlite3.OperationalError as e:
            raise StorageError(str(e)) from e

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """The only write path: one transaction at a time, committed or rolled back as a whole. Raises StorageError on disk problems."""
        with self._write_lock:
            try:
                self._writer.execute("BEGIN IMMEDIATE")
                try:
                    yield self._writer
                    self._writer.execute("COMMIT")
                except BaseException:
                    if self._writer.in_transaction:
                        self._writer.execute("ROLLBACK")  # SQLite may already have rolled back (disk full)
                    raise
            except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
                if isinstance(e, sqlite3.IntegrityError):
                    raise
                self._note_failure(e)
                raise StorageError(str(e)) from e
            if not self.saved_ok:
                log.warning("database is writable again; results are saved")
                self.saved_ok = True

    def _note_failure(self, e: Exception):
        if self.saved_ok:
            log.error(
                "cannot write the database (%s): results are NOT saved until this is fixed; computing continues", e
            )
        self.saved_ok = False
        self.last_error = str(e)

    # ---- upkeep
    def size_bytes(self) -> int:
        with self.read() as c:
            return c.execute("PRAGMA page_count").fetchone()[0] * c.execute("PRAGMA page_size").fetchone()[0]

    def close(self):
        """Fold the WAL into the main file so the database is one clean file again, then close everything."""
        with self._write_lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error as e:
                log.warning("checkpoint at shutdown failed: %s", e)
            for conn in self._readers + [self._writer]:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    # ---- operations used by `python -m server.db`
    def backup(self, destination: Path) -> Path:
        """Consistent copy while the server runs (SQLite online backup); written next to the target and renamed, so a half file never appears."""
        destination = Path(destination)
        tmp = destination.with_name(destination.name + ".partial")
        with self.read() as src:
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
            finally:
                dst.close()
        os.replace(tmp, destination)
        return destination

    def check(self) -> list[str]:
        """Problems found (empty list = healthy): integrity, foreign keys, schema version."""
        with self.read() as c:
            problems = [r[0] for r in c.execute("PRAGMA integrity_check").fetchall() if r[0] != "ok"]
            problems += [
                f"foreign key violation in {r[0]} row {r[1]}" for r in c.execute("PRAGMA foreign_key_check").fetchall()
            ]
            version = migrate.current_version(c)
        if version != migrate.latest_version():
            problems.append(f"schema version {version}, code expects {migrate.latest_version()}")
        return problems

    def stats(self) -> dict:
        with self.read() as c:
            counts = {
                t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("workspaces", "orders", "jobs", "plans", "markers")
            }
            jobs = c.execute("SELECT MIN(created_at), MAX(created_at) FROM jobs").fetchone()
            by_status = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")}
            wal = Path(f"{self.path}-wal")
            return {
                "file": str(self.path),
                "schema_version": migrate.current_version(c),
                "size_bytes": self.size_bytes(),
                "wal_bytes": wal.stat().st_size if wal.exists() else 0,
                "rows": counts,
                "jobs_by_status": by_status,
                "oldest_job": jobs[0],
                "newest_job": jobs[1],
                "saving": self.saved_ok,
            }
