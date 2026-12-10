import subprocess

from agentcore import config, gitwt, machine

HELP = "Run the project's verify command (quick by default) with this machine's test workers."


def register(parser) -> None:
    parser.add_argument("kind", nargs="?", default="quick", choices=["quick", "full", "e2e", "e2e_full"])
    parser.add_argument("--print", dest="show", action="store_true", help="print the command, run nothing")
    parser.set_defaults(func=run)


def run(args) -> int:
    project = config.load_project(".")
    if project is None:
        print("not inside a git repository")
        return 1
    command = (project.get("verify", args.kind) or "").strip()
    if not command:
        print(f"verify.{args.kind} is empty in .arp/config.toml")
        return 1
    command = machine.expand(command)
    if args.show:
        print(command)
        return 0
    code = subprocess.run(command, shell=True, cwd=str(project.root)).returncode
    if code == 0 and args.kind == "quick" and not gitwt.dirty_files(project.root):
        from agentcore import preview

        if note := preview.refresh_for(project.root):
            print(note)
    return code
