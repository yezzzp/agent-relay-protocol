"""The machine's memory: how many test workers, and room for a full verify.

Per machine, so it lives in the user config (``~/.config/agent-core/config.toml``):

    [machine]
    test_workers = 4      # replaces {workers} in the verify commands
    full_verify_gb = 6    # free memory a full verify needs
    max_dev_webs = 1      # dev web servers allowed during a full verify, besides the integration one
    parallel_verify_gb = 9  # free memory to run unit and e2e side by side (integrate.parallel)

Origin: a 14 GB WSL froze with three dev webs, two APIs and ``pytest -n 8`` at once (owner, 2026-12-09).
"""

import time
from dataclasses import dataclass
from pathlib import Path

from agentcore import config, gitwt

DEFAULTS = {"test_workers": 4, "full_verify_gb": 6, "max_dev_webs": 1, "parallel_verify_gb": 9}
LEFT_BEHIND = ("ready", "idle", "integrated")


def settings() -> dict:
    return {**DEFAULTS, **config.load_user().get("machine", {})}


def workers() -> int:
    return max(1, int(settings()["test_workers"]))


def expand(command: str) -> str:
    return command.replace("{workers}", str(workers()))


def meminfo_mb() -> dict[str, float]:
    found = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("MemTotal", "MemAvailable"):
                found[key] = int(rest.split()[0]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return found


def available_mb() -> float | None:
    return meminfo_mb().get("MemAvailable")


@dataclass
class Server:
    worktree: Path
    branch: str
    pids: list[int]
    mb: float
    web: bool


def is_web(pid: int) -> bool:
    """A dev server that is not an API one: next, vite, `pnpm dev`… (node, 1–2.5 GB each)."""
    line = " ".join(gitwt._cmdline(pid))
    return not any(api in line for api in ("uvicorn", "gunicorn", "manage.py", "flask"))


def servers(main: Path) -> list[Server]:
    found = []
    for w in gitwt.worktrees(main):
        pids = gitwt.server_pids(w["path"])
        if pids:
            found.append(Server(w["path"], w["branch"], pids, gitwt.rss_mb(pids), any(is_web(p) for p in pids)))
    return found


def state_of(path: Path, cfg: dict) -> str:
    from agentcore.cmd_sessions import read_state

    last = gitwt.git(path, "log", "-1", "--format=%ct").stdout.strip()
    return read_state(path, float(last or 0), float(cfg["sessions"]["idle_hours"]))


def room_for_parallel() -> tuple[bool, str]:
    """Unit and e2e side by side add their peaks (a web build plus the test workers); a WSL short of
    memory freezes (owner, 2026-12-17), so without room they run one after the other."""
    need = float(settings()["parallel_verify_gb"])
    avail = available_mb()
    if avail is None or avail >= need * 1024:
        return True, ""
    return False, f"{avail / 1024:.1f} GB free, side by side needs {need:g} GB"


def make_room(main: Path, cfg: dict, keep: set[Path]) -> tuple[bool, list[str], list[str]]:
    """Room for a full verify: free memory and at most ``max_dev_webs`` dev webs outside ``keep``.

    Stops first the servers nobody is looking at: worktrees whose session is ready, idle or
    integrated. A session that is working or waiting on the owner keeps its server; if the room
    is still short, returns the list of what to stop. Returns (ok, stopped, still_in_the_way)."""
    want = settings()
    need_mb = float(want["full_verify_gb"]) * 1024
    max_webs = int(want["max_dev_webs"])
    keep = {k.resolve() for k in keep}
    stopped = []

    def others() -> list[Server]:
        return [s for s in servers(main) if s.worktree.resolve() not in keep]

    def short(now: list[Server]) -> bool:
        avail = available_mb()
        return (avail is not None and avail < need_mb) or sum(s.web for s in now) > max_webs

    now = others()
    if not short(now):
        return True, [], []
    for s in now:
        if state_of(s.worktree, cfg) in LEFT_BEHIND:
            gitwt.stop_servers(s.worktree)
            stopped.append(f"{s.branch or s.worktree.name} ({s.mb:.0f} MB)")
    if stopped:
        time.sleep(2)
        now = others()
    if not short(now):
        return True, stopped, []
    avail = available_mb()
    blocking = [f"{s.branch or s.worktree.name}: {s.mb:.0f} MB, {'web' if s.web else 'api'} in {s.worktree}"
                for s in now]
    if avail is not None:
        blocking.append(f"free memory {avail / 1024:.1f} GB, a full verify needs {need_mb / 1024:.0f} GB")
    return False, stopped, blocking
