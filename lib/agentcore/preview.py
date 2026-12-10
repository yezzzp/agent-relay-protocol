"""Preview groups: several sessions, one port (owner, 2026-12-09).

Sessions whose branches do not clash share one preview: a worktree ``{root}-wt/preview-<group>``
on branch ``preview/<group>`` = the integration tip + every member branch merged, served by one
dev web and one API on one QA database. Each session keeps its own worktree, branch and
conversation; the preview is derived and rebuilt on every refresh, so nobody edits it.

The group also integrates together (see ``integrate.integrate``): a member that is ready waits
for the others, and the last one lands them all in one full verify.

State: ``<main>/.arp/preview/<group>.json`` = {"members": [...], "web": port, "api": port, "db": name}.
"""

import json
import re
import subprocess
from pathlib import Path

from agentcore import config, gitwt

DEFAULT_GROUP = "main"
MARKER = Path(".arp") / "preview-of"


def _folder(main: Path) -> Path:
    return main / ".arp" / "preview"


def _state_path(main: Path, group: str) -> Path:
    return _folder(main) / f"{group}.json"


def load(main: Path, group: str) -> dict:
    path = _state_path(main, group)
    if not path.is_file():
        return {"members": []}
    return json.loads(path.read_text())


def save(main: Path, group: str, state: dict) -> None:
    _folder(main).mkdir(parents=True, exist_ok=True)
    _state_path(main, group).write_text(json.dumps(state, indent=2) + "\n")


def groups(main: Path) -> dict[str, dict]:
    folder = _folder(main)
    return {p.stem: json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))} if folder.is_dir() else {}


def group_of(main: Path, branch: str) -> str | None:
    return next((g for g, s in groups(main).items() if branch in s.get("members", [])), None)


def worktree_path(main: Path, cfg: dict, group: str) -> Path:
    return Path(cfg["env"]["worktree"].format(root=str(main), name=f"preview-{group}"))


def branch_name(group: str) -> str:
    return f"preview/{group}"


def is_preview(branch: str) -> bool:
    return branch.startswith("preview/")


def settings(cfg: dict) -> dict:
    return {"start": "", "db_create": "", "db_drop": "", "migrate": "", "exclusive": [],
            "db_name": "{project}_preview_{group}", **cfg.get("preview", {})}


def changed_files(main: Path, integ: str, branch: str) -> set[str]:
    out = gitwt.git(main, "diff", "--name-only", f"{integ}...{branch}").stdout
    return {line for line in out.splitlines() if line}


def exclusive_clash(main: Path, cfg: dict, branch: str, members: list[str]) -> str | None:
    """Two branches that both touch an exclusive path (migrations) cannot share one database."""
    prefixes = settings(cfg)["exclusive"]
    if not prefixes:
        return None
    integ = cfg["branches"]["integration"]
    mine = {f for f in changed_files(main, integ, branch) if f.startswith(tuple(prefixes))}
    if not mine:
        return None
    for other in members:
        theirs = {f for f in changed_files(main, integ, other) if f.startswith(tuple(prefixes))}
        if theirs:
            return f"{other} also changes {', '.join(sorted(theirs)[:3])}"
    return None


def _scripts_dir(main: Path, cfg: dict) -> Path:
    """Where the project's scripts live: the integration worktree (the main checkout may be on a
    docs branch without them)."""
    integ = cfg["branches"]["integration"]
    wt = Path(cfg["branches"]["integration_worktree"].format(root=str(main), integration=integ))
    return wt if wt.is_dir() else main


def _ensure_worktree(main: Path, cfg: dict, group: str) -> Path:
    wt = worktree_path(main, cfg, group)
    integ = cfg["branches"]["integration"]
    if not wt.is_dir():
        gitwt.git(main, "worktree", "prune")
        gitwt.git(main, "branch", "-f", branch_name(group), integ)
        made = gitwt.git(main, "worktree", "add", str(wt), branch_name(group))
        if made.returncode != 0:
            raise RuntimeError(made.stderr.strip())
        source = Path(cfg["branches"]["integration_worktree"].format(root=str(main), integration=integ))
        for rel in cfg["env"].get("copy", []):
            if (source / rel).is_file():
                (wt / rel).write_bytes((source / rel).read_bytes())
    (wt / MARKER).parent.mkdir(exist_ok=True)
    (wt / MARKER).write_text(group + "\n")
    return wt


def rebuild(main: Path, cfg: dict, group: str, members: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """The preview = integration tip + each member, in order. A member that clashes is left out.
    Returns (merged, {left_out: conflicting files})."""
    wt = _ensure_worktree(main, cfg, group)
    integ = cfg["branches"]["integration"]
    gitwt.git(wt, "merge", "--abort")
    gitwt.git(wt, "reset", "--hard", "-q", integ)
    merged, out = [], {}
    for b in members:
        m = gitwt.git(wt, "merge", "--no-ff", "--no-edit", "-q", b)
        if m.returncode == 0:
            merged.append(b)
            continue
        out[b] = gitwt.git(wt, "diff", "--name-only", "--diff-filter=U").stdout.split()
        gitwt.git(wt, "merge", "--abort")
    if merged and (migrate := settings(cfg)["migrate"]):
        gitwt.sh(_fill(migrate, load(main, group)), wt)
    return merged, out


def _fill(command: str, state: dict) -> str:
    """Placeholders of every [preview] command: {web_port} {api_port} {db} {name} {group}."""
    return (command.replace("{web_port}", str(state.get("web", "")))
            .replace("{api_port}", str(state.get("api", "")))
            .replace("{db}", str(state.get("db", "")))
            .replace("{name}", str(state.get("db", "")))
            .replace("{group}", str(state.get("group", ""))))


def _used_ports(main: Path) -> tuple[set[int], set[int]]:
    web, api = set(), set()
    for w in gitwt.worktrees(main):
        f = w["path"] / ".arp" / "ports"
        if f.is_file():
            for line in f.read_text().splitlines():
                key, _, value = line.partition("=")
                if value.isdigit():
                    (web if key == "web" else api).add(int(value))
    return web, api


def _free(start: int, used: set[int]) -> int:
    while start in used:
        start += 1
    return start


def running(main: Path, cfg: dict, group: str) -> bool:
    wt = worktree_path(main, cfg, group)
    return wt.is_dir() and bool(gitwt.server_pids(wt))


def start(main: Path, cfg: dict, group: str, state: dict) -> str:
    """Start the group's servers once, in the background. Returns what happened, for the session."""
    wt = worktree_path(main, cfg, group)
    if running(main, cfg, group):
        return "servers already running"
    command = settings(cfg)["start"]
    if not command:
        return "preview.start is empty in .arp/config.toml: start the servers by hand on the ports above"
    log = (wt / ".arp" / "preview.log").open("a")
    subprocess.Popen(_fill(command, state), shell=True, cwd=str(wt), stdout=log, stderr=subprocess.STDOUT,
                     stdin=subprocess.DEVNULL, start_new_session=True)
    return f"servers starting (log: {wt / '.arp' / 'preview.log'})"


def stop(main: Path, cfg: dict, group: str) -> int:
    wt = worktree_path(main, cfg, group)
    return gitwt.stop_servers(wt) if wt.is_dir() else 0


def dissolve(main: Path, cfg: dict, group: str) -> None:
    """No members left: stop the servers, drop the QA database, remove the worktree and branch."""
    state = load(main, group)
    stop(main, cfg, group)
    wt = worktree_path(main, cfg, group)
    if (drop := settings(cfg)["db_drop"]) and state.get("db"):
        gitwt.sh(_fill(drop, state), _scripts_dir(main, cfg))
    if wt.is_dir():
        gitwt.git(main, "worktree", "remove", "--force", str(wt))
    gitwt.git(main, "branch", "-D", branch_name(group))
    _state_path(main, group).unlink(missing_ok=True)


def join(main: Path, cfg: dict, branch: str, group: str) -> tuple[bool, str]:
    current = group_of(main, branch)
    if current and current != group:
        return False, f"{branch} is already in group {current}; `arp preview leave` first"
    state = load(main, group)
    members = [m for m in state["members"] if m != branch]
    if clash := exclusive_clash(main, cfg, branch, members):
        return False, f"cannot share group {group}: {clash}. Use another group: `arp preview join <name>`"
    new = not state["members"]
    if new:
        used_web, used_api = _used_ports(main)
        state["web"] = _free(int(cfg["env"]["web_port"]), used_web)
        state["api"] = _free(int(cfg["env"]["api_port"]), used_api)
        state["group"] = group
        state["db"] = (settings(cfg)["db_name"].replace("{project}", gitwt.sanitize(main.name))
                       .replace("{group}", gitwt.sanitize(group)))
    save(main, group, {**state, "members": members + [branch]})
    try:
        merged, out = rebuild(main, cfg, group, members + [branch])
    except RuntimeError as err:
        save(main, group, {**state, "members": members})
        return False, f"could not make the preview worktree: {err}"
    if branch in out:
        save(main, group, {**state, "members": merged})
        rebuild(main, cfg, group, merged)
        files = ", ".join(out[branch]) or "see git"
        return False, f"{branch} clashes with group {group} in: {files}. Use another group, or wait for them"
    wt = worktree_path(main, cfg, group)
    (wt / ".arp" / "ports").write_text(f"web={state['web']}\napi={state['api']}\n")
    if new and (create := settings(cfg)["db_create"]):
        rc, text, _ = gitwt.sh(_fill(create, state), _scripts_dir(main, cfg))
        if rc != 0:
            return True, f"joined, but preview.db_create failed:\n{text[-800:]}"
        if migrate := settings(cfg)["migrate"]:
            gitwt.sh(_fill(migrate, state), wt)
    started = start(main, cfg, group, state)
    others = [m for m in merged if m != branch]
    return True, (f"group {group}: web {state['web']}, api {state['api']}, database {state['db']}; "
                  f"{started}. Together with: {', '.join(others) or 'nobody yet'}")


def leave(main: Path, cfg: dict, branch: str) -> str:
    group = group_of(main, branch)
    if not group:
        return f"{branch} is in no preview group"
    state = load(main, group)
    members = [m for m in state["members"] if m != branch]
    if not members:
        dissolve(main, cfg, group)
        return f"left group {group}; it was empty, so its servers and worktree were removed"
    save(main, group, {**state, "members": members})
    rebuild(main, cfg, group, members)
    return f"left group {group}; the preview now holds: {', '.join(members)}"


def refresh(main: Path, cfg: dict, group: str) -> str:
    state = load(main, group)
    if not state["members"]:
        return f"group {group} has no members"
    merged, out = rebuild(main, cfg, group, state["members"])
    note = "".join(f"\n  left out {b}: clashes in {', '.join(f) or '?'}" for b, f in out.items())
    if not running(main, cfg, group):
        note += f"\n  {start(main, cfg, group, state)}"
    return f"group {group} rebuilt: {', '.join(merged)}{note}"


def refresh_for(path: Path | str) -> str | None:
    """After a commit in a member's worktree (called by `arp verify` when it passes)."""
    project = config.load_project(path)
    main = config.main_root(path)
    root = config.git_root(path)
    if project is None or main is None or root is None:
        return None
    branch = gitwt.git(root, "branch", "--show-current").stdout.strip()
    group = group_of(main, branch)
    return refresh(main, project.config, group) if group else None


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-") or DEFAULT_GROUP


def overlaps(main: Path | str, cfg: dict) -> list[tuple[str, str, list[str]]]:
    """Pairs of open task branches that change the same files (owner, 2026-12-09: sessions that
    step on each other agree who goes first). Uncommitted changes count too."""
    integ, prod = cfg["branches"]["integration"], cfg["branches"]["production"]
    touched: dict[str, set[str]] = {}
    for w in gitwt.worktrees(main):
        b = w["branch"]
        if not b or b in (integ, prod) or is_preview(b):
            continue
        if gitwt.git(main, "merge-base", "--is-ancestor", b, integ).returncode == 0 and not gitwt.dirty_files(w["path"]):
            continue
        files = changed_files(main, integ, b) | {line[3:].strip('"') for line in gitwt.dirty_files(w["path"])}
        if files:
            touched[b] = files
    names = sorted(touched)
    return [(a, b, sorted(touched[a] & touched[b])) for i, a in enumerate(names) for b in names[i + 1:]
            if touched[a] & touched[b]]


def overlap_lines(main: Path, cfg: dict, branch: str) -> list[str]:
    mine = [(b if a == branch else a, files) for a, b, files in overlaps(main, cfg) if branch in (a, b)]
    if not mine:
        return []
    lines = ["## Other sessions touch your files"]
    for other, files in mine:
        shown = ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
        lines.append(f"- {other}: {shown}")
    lines.append("Agree with that session who goes first (SendMessage; `ListAgents` finds it), and tell the "
                 "owner in one line. The second one starts after the first lands, from the new integration tip.")
    return lines
