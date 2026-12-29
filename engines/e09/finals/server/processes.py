"""Safety net for engine child processes: whatever happens to a job, no engine process outlives it."""

from __future__ import annotations
import logging, os, signal, subprocess
from pathlib import Path

log = logging.getLogger("cutplan.processes")


def _children(pid: int) -> list[tuple[int, str]]:
    """[(pid, command name)] of the direct children of `pid` (Linux: /proc, macOS: ps)."""
    out = []
    if Path("/proc/self/stat").exists():
        for p in Path("/proc").glob("[0-9]*/stat"):
            try:
                text = p.read_text()
                name = text[text.index("(") + 1 : text.rindex(")")]
                ppid = int(text[text.rindex(")") + 2 :].split()[1])
            except (OSError, ValueError):
                continue
            if ppid == pid:
                out.append((int(p.parent.name), name))
        return out
    try:
        lines = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=5
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return out
    for line in lines:
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[1] == str(pid):
            out.append((int(parts[0]), os.path.basename(parts[2])))
    return out


def kill_engine_children(engine_path: str) -> int:
    """Kill leftover engine processes started by this server; returns how many were killed."""
    names = {os.path.basename(engine_path)[:15], "nice"}  # Linux truncates comm to 15 characters
    killed = 0
    for pid, name in _children(os.getpid()):
        if name[:15] in names:
            try:
                os.kill(pid, signal.SIGKILL)
                killed += 1
            except ProcessLookupError:
                pass
    if killed:
        log.warning("killed %d leftover engine process(es)", killed)
    return killed
