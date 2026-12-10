"""SessionEnd hook: a session that closes stops the dev servers it left in its worktree.

Called by hooks/hooks.json with the hook payload on stdin. Never fails the session.
Kept running: the integration and production worktrees (they serve the owner), a preview
worktree (shared by a group), a worktree where another agent session is still open, and
``/clear`` (the same session goes on).
"""

import json
import sys
from pathlib import Path

from agentcore import config, gitwt

HELP = "Session-end hook (used by the plugin; stops this worktree's dev servers)."


def register(parser) -> None:
    parser.add_argument("--cwd", default=None, help="override the payload's cwd")
    parser.set_defaults(func=run)


def protected(main: Path, cfg: dict) -> set[Path]:
    br = cfg["branches"]
    return {
        Path(br["integration_worktree"].format(root=str(main), integration=br["integration"])).resolve(),
        Path(br["production_worktree"].format(root=str(main), production=br["production"])).resolve(),
    }


def run(args) -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}") if args.cwd is None else {}
    except (json.JSONDecodeError, OSError):
        payload = {}
    try:
        if payload.get("reason") == "clear":
            return 0
        root = config.git_root(args.cwd or payload.get("cwd") or ".")
        main = config.main_root(root) if root else None
        project = config.load_project(root) if root else None
        if root is None or main is None or project is None:
            return 0
        if root.resolve() in protected(main, project.config) or (root / ".arp" / "preview-of").is_file():
            return 0
        if gitwt.claude_count([root]) > 1:
            return 0
        stopped = gitwt.stop_servers(root)
        if stopped:
            print(f"agent-core: stopped {stopped} dev server process(es) in {root.name}")
    except Exception:  # noqa: BLE001 - a hook must never break the session
        pass
    return 0
