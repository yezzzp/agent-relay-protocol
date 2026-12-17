"""The scripted integrator (``arp integrate``) and the release (``arp release``)."""

import fcntl
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from agentcore import config, gitwt, machine

RUN_PY = Path(__file__).resolve().parent.parent / "run.py"


@contextmanager
def lock(main: Path):
    (main / ".arp").mkdir(exist_ok=True)
    handle = open(main / ".arp" / "integrate.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        yield False
        return
    try:
        yield True
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def has_test_run() -> bool:
    return importlib.util.find_spec("agentcore.cmd_test_run") is not None


def wrap(command: str, tier: str, record: bool) -> str:
    if record and has_test_run():
        import shlex

        return (
            f"{shlex.quote(sys.executable)} -I {shlex.quote(str(RUN_PY))} test-run "
            f"--tier {tier} --runner integrator -- sh -c {shlex.quote(command)}"
        )
    return command


LABEL = {True: "pass", False: "FAIL", None: "stop"}


class Report:
    def __init__(self, main: Path, branch: str, title: str):
        self.main, self.branch, self.title = main, branch, title
        self.steps: list[tuple[str, bool, float]] = []
        self.tail = ""
        self.sha = ""
        self.outcome = "refused"
        self.fix = ""
        self.when = datetime.now()
        self.batch: list[str] = []

    def step(self, name, ok, secs, output=""):
        """ok: True passed, False failed, None stopped because another step failed."""
        self.steps.append((name, ok, secs))
        if ok is False:
            self.tail = "\n".join(output.rstrip().splitlines()[-40:])

    def write(self) -> Path:
        folder = self.main / ".arp" / "integration"
        folder.mkdir(parents=True, exist_ok=True)
        slug = self.branch.replace("/", "-")
        path = folder / f"{self.when:%Y-%m-%d-%H%M%S}-{slug}.md"
        lines = [
            f"# {self.title}: {self.branch}",
            "",
            f"- Result: {self.outcome}",
            f"- Branch: {self.branch}",
            f"- Commit: {self.sha or 'n/a'}",
            *([f"- Verified together with: {', '.join(b for b in self.batch if b != self.branch)}"]
              if len(self.batch) > 1 else []),
            "",
            "## Steps",
        ]
        for name, ok, secs in self.steps:
            lines.append(f"- {LABEL[ok]} {name} ({secs:.1f}s)")
        if not self.steps:
            lines.append("- none ran")
        if self.tail:
            lines += ["", "## Output of the failing step (last 40 lines)", "", "```", self.tail, "```"]
        if self.fix:
            lines += ["", "## Who must fix what", "", self.fix]
        path.write_text("\n".join(lines) + "\n")
        return path


def finish(report: Report, code: int) -> int:
    path = report.write()
    print(f"{report.title.lower()} {report.branch}: {report.outcome}")
    for name, ok, secs in report.steps:
        print(f"  {({True: 'ok  ', False: 'FAIL', None: 'stop'})[ok]} {name} ({secs:.1f}s)")
    if report.fix:
        print(report.fix)
    print(f"report: {path}")
    return code


def ensure_worktree(main: Path, path: Path, branch: str) -> tuple[Path, str | None]:
    """Find or create the worktree holding the branch. Returns (path, error)."""
    existing = {w["path"].resolve(): w for w in gitwt.worktrees(main)}
    holder = next((w["path"] for w in existing.values() if w["branch"] == branch), None)
    if holder is not None:
        path = holder
    if path.resolve() in existing and not path.is_dir():
        gitwt.git(main, "worktree", "prune")
        existing.pop(path.resolve())
    if path.resolve() in existing:
        w = existing[path.resolve()]
        if w["branch"] != branch:
            return path, f"{path} is on '{w['branch']}', expected '{branch}'"
        if gitwt.dirty_files(path):
            return path, f"{path} has uncommitted changes"
        return path, None
    path.parent.mkdir(parents=True, exist_ok=True)
    out = gitwt.git(main, "worktree", "add", str(path), branch)
    return path, (None if out.returncode == 0 else out.stderr.strip())


def conflict_files(wt: Path) -> list[str]:
    out = gitwt.git(wt, "diff", "--name-only", "--diff-filter=U").stdout
    return out.split()


def run_steps(report, project, wt, commands, tier_record) -> bool:
    for name, command, tier in commands:
        if not command:
            continue
        command = machine.expand(command)
        rc, out, secs = gitwt.sh(wrap(command, tier, tier_record) if tier else command, wt)
        report.step(name, rc == 0, secs, out)
        if rc != 0:
            return False
    return True


def _stop(proc: subprocess.Popen) -> None:
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(wait)
            return
        except subprocess.TimeoutExpired:
            continue


def run_parallel(report, wt, commands, tier_record) -> bool:
    """Every command at once; the first to fail stops the rest (their whole process group), so a
    red unit run does not wait for the e2e. The failing step is reported last."""
    running = []
    for name, command, tier in commands:
        if not command:
            continue
        command = machine.expand(command)
        out = tempfile.TemporaryFile(mode="w+", errors="replace")
        proc = subprocess.Popen(wrap(command, tier, tier_record) if tier else command, shell=True,
                                cwd=str(wt), stdout=out, stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)
        running.append((name, proc, out, time.monotonic()))
    while running:
        time.sleep(0.2)
        for item in list(running):
            name, proc, out, start = item
            if proc.poll() is None:
                continue
            running.remove(item)
            secs = time.monotonic() - start
            out.seek(0)
            text = out.read()
            out.close()
            if proc.returncode == 0:
                report.step(name, True, secs)
                continue
            for other, oproc, oout, ostart in running:
                _stop(oproc)
                oout.close()
                report.step(f"{other} (stopped: {name} failed)", None, time.monotonic() - ostart)
            report.step(name, False, secs, text)
            return False
    return True


def undo(wt: Path, sha: str):
    gitwt.git(wt, "reset", "--hard", sha)


def _slug(branch: str) -> str:
    return branch.replace("/", "-")


def _queue_dir(main: Path) -> Path:
    return main / ".arp" / "integration" / "queue"


def _result_path(main: Path, branch: str) -> Path:
    return main / ".arp" / "integration" / "results" / f"{_slug(branch)}.json"


def _queued(main: Path) -> list[str]:
    folder = _queue_dir(main)
    entries = sorted(folder.glob("*"), key=lambda f: f.stat().st_mtime) if folder.is_dir() else []
    return [f.read_text().strip() for f in entries if f.read_text().strip()]


def _enqueue(main: Path, branch: str) -> None:
    folder = _queue_dir(main)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / _slug(branch)).write_text(branch + "\n")


def _dequeue(main: Path, branch: str) -> None:
    (_queue_dir(main) / _slug(branch)).unlink(missing_ok=True)


def _set_result(main: Path, branch: str, outcome: str, code: int, report: Path | None) -> None:
    import json

    path = _result_path(main, branch)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"outcome": outcome, "code": code, "report": str(report or "")}))
    _dequeue(main, branch)


def unverified_marker(main: Path) -> Path:
    """While a batch is merged but not yet verified, the integration branch points at an
    unverified merge: this file holds the last verified commit, for `arp worktrees new`."""
    return main / ".arp" / "integration" / "verifying"


def light_only(wt: Path, base: str, patterns: list[str]) -> list[str]:
    """The files changed since `base` when every one matches a light pattern (docs, notes), else
    []: such a batch cannot break the build, so the full verify is skipped (owner, 2026-12-09)."""
    from fnmatch import fnmatch

    if not patterns:
        return []
    files = gitwt.git(wt, "diff", "--name-only", base, "HEAD").stdout.split()
    if files and all(any(fnmatch(f, p) for p in patterns) for f in files):
        return files
    return []


def _settings(cfg: dict, main: Path) -> tuple[str, Path, list]:
    integ = cfg["branches"]["integration"]
    wt = Path(cfg["branches"]["integration_worktree"].format(root=str(main), integration=integ))
    db = cfg["env"]["db_rebuild"]
    unit = "integrate" if (cfg["verify"].get("integrate") or "").strip() else "full"
    plan = [
        ("db_rebuild", db.replace("{name}", gitwt.test_db(cfg, wt)) if db else "", None),
        (f"verify.{unit}", cfg["verify"][unit], "unit"),
        ("verify.e2e", cfg["verify"]["e2e"], "e2e"),
    ]
    return integ, wt, plan


def _batch(project, main: Path, branches: list[str], keep_servers: bool) -> None:
    """Merge every branch, verify once, land all. On a failure with more than one branch, each
    is tried alone, so the good ones land and only the guilty one is refused."""
    cfg = project.config
    integ, wt_path, plan = _settings(cfg, main)
    title = " + ".join(branches)
    report = Report(main, title, "Integration")
    wt, err = ensure_worktree(main, wt_path, integ)
    if err:
        report.fix = f"Integration worktree problem: {err}"
        path = report.write()
        for b in branches:
            _set_result(main, b, "refused", 1, path)
        return
    pre = gitwt.git(wt, "rev-parse", "HEAD").stdout.strip()
    marker = unverified_marker(main)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(pre + "\n")
    try:
        _merge_verify_land(project, main, branches, keep_servers, cfg, integ, wt, plan, pre)
    finally:
        marker.unlink(missing_ok=True)


def _merge_verify_land(project, main, branches, keep_servers, cfg, integ, wt, plan, pre) -> None:
    sources = {w["branch"]: w for w in gitwt.worktrees(main)}
    merged: list[str] = []
    for b in branches:
        if gitwt.git(main, "merge-base", "--is-ancestor", b, integ).returncode == 0:
            _set_result(main, b, "nothing to integrate", 0, None)
            continue
        merge = gitwt.git(wt, "merge", "--no-ff", "--no-edit", b)
        if merge.returncode == 0:
            merged.append(b)
            continue
        files = conflict_files(wt)
        gitwt.git(wt, "merge", "--abort")
        if merged:  # it may only clash with a branch of this batch: next round, against the new tip
            _enqueue(main, b)
            continue
        one = Report(main, b, "Integration")
        one.step("merge", False, 0, merge.stdout + merge.stderr)
        one.fix = (f"Session on {b} must merge {integ} into its branch and resolve conflicts in: "
                   + (", ".join(files) or "see output"))
        _set_result(main, b, "refused", 1, one.write())
    if not merged:
        return
    report = Report(main, " + ".join(merged), "Integration")
    report.step("merge" + (f" ({len(merged)} branches)" if len(merged) > 1 else ""), True, 0)
    light = light_only(wt, pre, cfg.get("integrate", {}).get("light", []) or [])
    if light:
        report.step(f"verify skipped: only light paths changed ({len(light)} files)", True, 0)
        plan = []
    room, stopped, blocking = (True, [], []) if light else machine.make_room(main, cfg, keep={wt})
    if stopped:
        report.step(f"stopped idle dev servers: {', '.join(stopped)}", True, 0)
    if not room:
        undo(wt, pre)
        report.step("memory for the full verify", False, 0, "\n".join(blocking))
        report.fix = ("Not enough room for the full verify (owner, 2026-12-09: one dev web at most). "
                      "Stop these, or mark their sessions ready, then ask again. Nothing was merged.\n"
                      + "\n".join(f"- {b}" for b in blocking))
        path = report.write()
        for b in merged:
            _set_result(main, b, "refused", 1, path)
        return
    os.environ["ARP_BASE"] = pre
    record = bool(cfg["tests"]["record"])
    side_by_side = bool(cfg.get("integrate", {}).get("parallel")) and len([c for _, c, _ in plan[1:] if c]) > 1
    if side_by_side:
        side_by_side, why = machine.room_for_parallel()
        if not side_by_side:
            report.step(f"unit and e2e one after the other: {why}", True, 0)
    if side_by_side:
        passed = run_steps(report, project, wt, plan[:1], record) and run_parallel(report, wt, plan[1:], record)
    else:
        passed = run_steps(report, project, wt, plan, record)
    if not passed:
        undo(wt, pre)
        if len(merged) > 1:
            report.fix = "The batch failed; each branch is tried alone next."
            report.write()
            for b in merged:
                _batch(project, main, [b], keep_servers)
            return
        failed = report.steps[-1][0]
        report.fix = (f"Session on {merged[0]} must fix '{failed}' (output above), then ask again. "
                      f"{integ} was left unchanged.")
        report.sha = gitwt.git(main, "rev-parse", "--short=12", merged[0]).stdout.strip()
        _set_result(main, merged[0], "refused", 1, report.write())
        return
    report.outcome = "landed"
    report.sha = gitwt.git(wt, "rev-parse", "--short=12", "HEAD").stdout.strip()
    for command in cfg.get("integrate", {}).get("after", []) or []:
        rc, out, secs = gitwt.sh(command, wt)
        report.step(f"after: {command}", rc == 0, secs, "" if rc == 0 else out)
    import time as _time

    for b in merged:
        source = sources.get(b)
        if source:
            state = source["path"] / ".arp" / "session-state"
            state.parent.mkdir(exist_ok=True)
            state.write_text(f"integrated\n{int(_time.time())}\n")
            if not keep_servers and (n := gitwt.stop_servers(source["path"])):
                report.step(f"stopped {n} dev server process(es) of {b}", True, 0)
    report.batch = merged
    for b in merged:  # one report per branch, so each session finds its own
        report.branch = b
        _set_result(main, b, "landed", 0, report.write())


def _drain(project, main: Path, keep_servers: bool) -> None:
    while waiting := _queued(main):
        _batch(project, main, waiting, keep_servers)


def _print_result(main: Path, branch: str) -> int:
    import json

    data = json.loads(_result_path(main, branch).read_text())
    print(f"integration {branch}: {data['outcome']}")
    if data["report"]:
        text = Path(data["report"]).read_text()
        for line in text.splitlines():
            if line.startswith(("- pass ", "- FAIL ", "- stop ")):
                print("  " + line[2:])
        if "## Who must fix what" in text:
            print(text.split("## Who must fix what", 1)[1].strip())
        print(f"report: {data['report']}")
    return int(data["code"])


def _hold_for_group(main: Path, cfg: dict, branch: str, group: str) -> list[str] | None:
    """A member that is ready waits for the rest of its preview group (owner, 2026-12-09: one
    verify for the group). Returns the branches to land together, or None when it must wait."""
    from agentcore import preview
    from agentcore.machine import state_of

    trees = {w["branch"]: w["path"] for w in gitwt.worktrees(main)}
    mine = trees.get(branch)
    if mine is not None:
        (mine / ".arp").mkdir(exist_ok=True)
        (mine / ".arp" / "session-state").write_text(f"ready\n{datetime.now().isoformat(timespec='seconds')}\n")
    members = preview.load(main, group)["members"]
    waiting = [m for m in members if m != branch and (m not in trees or state_of(trees[m], cfg) != "ready")]
    if waiting:
        print(f"held: {branch} is ready and waits for its preview group '{group}': "
              + ", ".join(f"{m} ({state_of(trees[m], cfg) if m in trees else 'no worktree'})" for m in waiting))
        print("The last member to be ready lands the whole group in one verify. "
              "To land this one alone: arp integrate --now " + branch)
        return None
    return [m for m in members if gitwt.git(main, "merge-base", "--is-ancestor", m,
                                            cfg["branches"]["integration"]).returncode != 0]


def _after_group(main: Path, cfg: dict, group: str) -> None:
    from agentcore import preview

    integ = cfg["branches"]["integration"]
    state = preview.load(main, group)
    left = [m for m in state["members"]
            if gitwt.git(main, "merge-base", "--is-ancestor", m, integ).returncode != 0]
    if not left:
        preview.dissolve(main, cfg, group)
        print(f"preview group '{group}' landed whole: its servers and worktree were removed")
        return
    preview.save(main, group, {**state, "members": left})
    preview.rebuild(main, cfg, group, left)


def integration_project(path: Path | str = "."):
    """The project as the integration branch configures it. A session's branch may carry an older
    .arp/config.toml (or one that loosens the checks): integrating and releasing follow the one
    already in the integration branch, so a change there reaches every branch at once (owner,
    2026-12-17). Before the integration worktree exists, the caller's config."""
    project = config.load_project(path)
    main = config.main_root(path)
    if project is None or main is None:
        return project
    cfg = project.config
    wt = Path(cfg["branches"]["integration_worktree"].format(
        root=str(main), integration=cfg["branches"]["integration"]))
    if (wt / ".arp" / "config.toml").is_file():
        return config.load_project(wt) or project
    return project


def integrate(branch: str, dry_run=False, keep_servers=False, now=False) -> int:
    project = integration_project(".")
    main = config.main_root(".")
    if project is None or main is None:
        print("not inside a git repository", file=sys.stderr)
        return 1
    cfg = project.config
    integ = cfg["branches"]["integration"]
    if gitwt.git(main, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").returncode != 0:
        print(f"no such branch: {branch}", file=sys.stderr)
        return 1
    if branch.startswith("preview/"):
        print(f"{branch} is a preview: integrate its members, not the preview", file=sys.stderr)
        return 1
    if branch in (integ, cfg["branches"]["production"]):
        print(f"{branch} is the integration or production branch; integrate a task branch", file=sys.stderr)
        return 1
    if not (cfg["verify"]["full"] or "").strip():
        print("verify.full is empty in .arp/config.toml: nothing would be checked, so nothing is merged. "
              "Set it (agent-init proposes one), then integrate again.", file=sys.stderr)
        return 1
    if gitwt.git(main, "merge-base", "--is-ancestor", branch, integ).returncode == 0:
        print(f"nothing to integrate: every commit of {branch} is already in {integ}")
        return 0
    source = next((w for w in gitwt.worktrees(main) if w["branch"] == branch), None)
    if source and (dirty := gitwt.dirty_files(source["path"])):
        report = Report(main, branch, "Integration")
        report.fix = (f"Session on {branch} must commit or stash {len(dirty)} uncommitted file(s) "
                      f"in {source['path']}, then ask again.")
        return finish(report, 1)
    if dry_run:
        return _dry_run(cfg, main, branch)

    from agentcore import preview

    group = preview.group_of(main, branch)
    together = [branch]
    if group and now:
        print(preview.leave(main, cfg, branch))
        group = None
    elif group:
        found = _hold_for_group(main, cfg, branch, group)
        if found is None:
            return 0
        together = found or [branch]
        preview.stop(main, cfg, group)  # it dissolves on landing; its web must not block the verify
        for other in together:
            src = next((w for w in gitwt.worktrees(main) if w["branch"] == other), None)
            if src and (dirty := gitwt.dirty_files(src["path"])):
                report = Report(main, other, "Integration")
                report.fix = (f"Group '{group}' cannot land: session on {other} has {len(dirty)} "
                              f"uncommitted file(s) in {src['path']}.")
                return finish(report, 1)
    for b in together:
        _result_path(main, b).unlink(missing_ok=True)
        _enqueue(main, b)
    told = False
    import time as _time

    while not _result_path(main, branch).exists():
        with lock(main) as got:
            if got:
                _drain(project, main, keep_servers)
                continue
        if not told:
            print(f"queued: another integration is running; {branch} goes in the next batch")
            told = True
        _time.sleep(1)
    code = 0
    for b in together:
        if b != branch and _result_path(main, b).exists():
            code = max(code, _print_result(main, b))
    code = max(code, _print_result(main, branch))
    if group:
        _after_group(main, cfg, group)
    return code


def _dry_run(cfg: dict, main: Path, branch: str) -> int:
    integ, wt_path, plan = _settings(cfg, main)
    with lock(main) as got:
        if not got:
            print("another integration is running; try the dry run when it finishes", file=sys.stderr)
            return 1
        wt, err = ensure_worktree(main, wt_path, integ)
        if err:
            print(f"Integration worktree problem: {err}", file=sys.stderr)
            return 1
        pre = gitwt.git(wt, "rev-parse", "HEAD").stdout.strip()
        merge = gitwt.git(wt, "merge", "--no-ff", "--no-commit", branch)
        files = conflict_files(wt) if merge.returncode != 0 else []
        gitwt.git(wt, "merge", "--abort")
        undo(wt, pre)
        if merge.returncode != 0:
            print(f"dry run: {branch} conflicts with {integ} in: " + (", ".join(files) or "see git output"))
            return 1
        print(f"dry run: {branch} merges cleanly into {integ}. Steps that would run:")
        for n, c, _ in plan:
            print(f"  {n}: {c or '(skipped, empty)'}")
        return 0


def release(tag: str) -> int:
    project = integration_project(".")
    main = config.main_root(".")
    if project is None or main is None:
        print("not inside a git repository", file=sys.stderr)
        return 1
    cfg = project.config
    integ, prod = cfg["branches"]["integration"], cfg["branches"]["production"]
    report = Report(main, tag, "Release")
    if not (cfg["verify"]["full"] or "").strip() or not (cfg["verify"]["e2e_full"] or "").strip():
        print("verify.full and verify.e2e_full must be set in .arp/config.toml before a release.", file=sys.stderr)
        return 1
    with lock(main) as got:
        if not got:
            print("another integration is running; try again when it finishes", file=sys.stderr)
            return 1
        if gitwt.git(main, "rev-parse", "-q", "--verify", f"refs/tags/{tag}").returncode == 0:
            report.fix = f"Tag {tag} already exists."
            return finish(report, 1)
        wt = Path(
            cfg["branches"]["production_worktree"].format(root=str(main), production=prod)
        )
        wt, err = ensure_worktree(main, wt, prod)
        if err:
            report.fix = f"Production worktree problem: {err}"
            return finish(report, 1)
        pre = gitwt.git(wt, "rev-parse", "HEAD").stdout.strip()
        merge = gitwt.git(wt, "merge", "--no-ff", "--no-edit", integ)
        if merge.returncode != 0:
            gitwt.git(wt, "merge", "--abort")
            undo(wt, pre)
            report.step("merge", False, 0, merge.stdout + merge.stderr)
            report.fix = f"{integ} does not merge cleanly into {prod}; resolve it before releasing."
            return finish(report, 1)
        report.step("merge", True, 0)
        os.environ["ARP_BASE"] = pre
        plan = [
            ("verify.full", cfg["verify"]["full"], "unit"),
            ("verify.e2e_full", cfg["verify"]["e2e_full"], "e2e_full"),
        ]
        if not run_steps(report, project, wt, plan, bool(cfg["tests"]["record"])):
            undo(wt, pre)
            report.fix = f"Fix '{report.steps[-1][0]}' on {integ}, then release again. {prod} was left unchanged."
            return finish(report, 1)
        tagged = gitwt.git(wt, "tag", "-a", tag, "-m", f"Release {tag}")
        if tagged.returncode != 0:
            undo(wt, pre)
            report.fix = f"Could not tag: {tagged.stderr.strip()}"
            return finish(report, 1)
        report.outcome = "released"
        report.sha = gitwt.git(wt, "rev-parse", "--short=12", "HEAD").stdout.strip()
        code = finish(report, 0)
        print(f"not pushed. To publish: git push origin {prod} {tag}")
        return code
