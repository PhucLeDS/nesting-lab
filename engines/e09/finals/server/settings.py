"""Server configuration, read once from environment variables (all optional, defaults suit a single demo machine).

CUTPLAN_HOST / CUTPLAN_PORT   address for run.sh / `python -m server`      0.0.0.0 / 8700
CUTPLAN_CORES                 cores the optimiser may use (all by default)  os.cpu_count()
CUTPLAN_DATA_DIR              where the SQLite history lives                finals/var
CUTPLAN_MAX_JOBS_PER_WORKSPACE finished jobs kept per browser workspace     50
CUTPLAN_RETENTION_DAYS        jobs older than this are deleted               30
CUTPLAN_MAX_DB_MB             database file size cap (oldest jobs go first)  300
CUTPLAN_MAX_WORKSPACE_MB      stored data per workspace                      20
CUTPLAN_MAX_PER_WORKSPACE     queued + running jobs of one workspace         6
CUTPLAN_SUBMITS_PER_MIN       job submissions per minute, per workspace and per address   10
CUTPLAN_NEW_WORKSPACES_PER_HOUR  workspaces one address may create          300
CUTPLAN_MAX_QUEUED            jobs waiting in the queue, all clients        12
CUTPLAN_MAX_PER_CLIENT        queued + running jobs of one address          8   (a whole room behind one Wi-Fi is one address)
CUTPLAN_MAX_BODY_MB           request body size limit                       8
CUTPLAN_TRUSTED_PROXIES       comma-separated addresses / CIDR ranges of reverse proxies whose X-Forwarded-For is believed (default none; needed behind nginx, Caddy, a cloud load balancer)
CUTPLAN_ORPHAN_S              a job nobody has polled for this long is stopped (best result kept); 0 = never   45
CUTPLAN_ORPHAN_HIDDEN_S       same, when the last poll came from a background tab (its timers are throttled)   180
CUTPLAN_MAX_BUDGET_S          longest time budget a job may ask for         570 (judging: hard limit of 10 minutes)
CUTPLAN_LOG_LEVEL             DEBUG / INFO / WARNING                        INFO
ENGINE_BIN                    nesting engine binary                         finals/engine/target/release/marker
"""

from __future__ import annotations
import os
from dataclasses import dataclass
from pathlib import Path

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parents[1]  # finals/


def _int(name: str, default: int, low: int = 1) -> int:
    try:
        return max(low, int(os.environ.get(name, default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    cores: int
    data_dir: Path
    max_jobs_per_workspace: int
    retention_days: int
    max_db_bytes: int
    max_workspace_bytes: int
    max_per_workspace: int
    submits_per_min: int
    new_workspaces_per_hour: int
    max_queued: int
    max_per_client: int
    max_body_bytes: int
    max_budget_s: int
    min_budget_s: int
    orphan_s: int
    orphan_hidden_s: int
    log_level: str
    version: str = VERSION
    trusted_proxies: tuple = ()

    @staticmethod
    def from_env() -> "Settings":
        return Settings(
            host=os.environ.get("CUTPLAN_HOST", "0.0.0.0"),
            port=_int("CUTPLAN_PORT", 8700),
            cores=_int("CUTPLAN_CORES", os.cpu_count() or 4),
            data_dir=Path(os.environ.get("CUTPLAN_DATA_DIR") or ROOT / "var"),
            max_jobs_per_workspace=_int("CUTPLAN_MAX_JOBS_PER_WORKSPACE", 50),
            retention_days=_int("CUTPLAN_RETENTION_DAYS", 30),
            max_db_bytes=_int("CUTPLAN_MAX_DB_MB", 300) * 1024 * 1024,
            max_workspace_bytes=_int("CUTPLAN_MAX_WORKSPACE_MB", 20) * 1024 * 1024,
            max_per_workspace=_int("CUTPLAN_MAX_PER_WORKSPACE", 6),
            submits_per_min=_int("CUTPLAN_SUBMITS_PER_MIN", 10),
            new_workspaces_per_hour=_int("CUTPLAN_NEW_WORKSPACES_PER_HOUR", 300),
            max_queued=_int("CUTPLAN_MAX_QUEUED", 12, 0),
            max_per_client=_int("CUTPLAN_MAX_PER_CLIENT", 8),
            max_body_bytes=_int("CUTPLAN_MAX_BODY_MB", 8) * 1024 * 1024,
            max_budget_s=_int("CUTPLAN_MAX_BUDGET_S", 570, 5),
            min_budget_s=_int("CUTPLAN_MIN_BUDGET_S", 5),
            trusted_proxies=tuple(
                x.strip() for x in os.environ.get("CUTPLAN_TRUSTED_PROXIES", "").split(",") if x.strip()
            ),
            orphan_s=_int("CUTPLAN_ORPHAN_S", 45, 0),
            orphan_hidden_s=_int("CUTPLAN_ORPHAN_HIDDEN_S", 180, 0),
            log_level=os.environ.get("CUTPLAN_LOG_LEVEL", "INFO").upper(),
        )


SETTINGS = Settings.from_env()
# the planner reads its core count from SOLVER_PROCS when it is imported, so this module must be imported first
os.environ.setdefault("SOLVER_PROCS", str(SETTINGS.cores))
