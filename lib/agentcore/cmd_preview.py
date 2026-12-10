from agentcore import config, gitwt, preview

HELP = "Preview groups: 'join [group]', 'leave', 'refresh [group]', 'status'. Several sessions, one port."


def register(parser) -> None:
    parser.add_argument("action", choices=["join", "leave", "refresh", "status"])
    parser.add_argument("group", nargs="?", default=None)
    parser.set_defaults(func=run)


def run(args) -> int:
    project = config.load_project(".")
    main = config.main_root(".")
    root = config.git_root(".")
    if project is None or main is None or root is None:
        print("not inside a git repository")
        return 1
    cfg = project.config
    branch = gitwt.git(root, "branch", "--show-current").stdout.strip()
    if args.action == "status":
        return status(main, cfg)
    if args.action == "refresh":
        group = args.group or preview.group_of(main, branch)
        if not group:
            print(f"{branch} is in no preview group; name one: arp preview refresh <group>")
            return 1
        print(preview.refresh(main, cfg, group))
        return 0
    if not branch or branch in (cfg["branches"]["integration"], cfg["branches"]["production"]) \
            or preview.is_preview(branch):
        print("run it from a task branch's worktree")
        return 1
    if args.action == "leave":
        print(preview.leave(main, cfg, branch))
        return 0
    ok, text = preview.join(main, cfg, branch, preview.slug(args.group or preview.DEFAULT_GROUP))
    print(text)
    return 0 if ok else 1


def status(main, cfg) -> int:
    from agentcore.machine import state_of

    found = preview.groups(main)
    if not found:
        print("no preview groups")
        return 0
    trees = {w["branch"]: w["path"] for w in gitwt.worktrees(main)}
    for group, state in found.items():
        up = "up" if preview.running(main, cfg, group) else "down"
        print(f"{group}: web {state.get('web')}, api {state.get('api')}, database {state.get('db')} ({up})")
        for m in state.get("members", []):
            print(f"  {m}: {state_of(trees[m], cfg) if m in trees else 'no worktree'}")
    return 0
