"""Local command boundary for durable workspaces. Device selection stays on the host."""

import sys

from .common import parse_json
from .errors import require


def register(commands):
    parser = commands.add_parser("workspace", help="Keep source revisions and evidence independently of compute")
    actions = parser.add_subparsers(dest="workspace_action", required=True)

    def command(name, help_text, *, version=False):
        item = actions.add_parser(name, help=help_text, allow_abbrev=False)
        item.add_argument("name", help="private workspace name")
        if version:
            item.add_argument("--at", help="pin an ancestor revision instead of using HEAD")
        return item

    item = command("init", "Import a trusted project into local storage without starting a simulator")
    item.add_argument("-p", "--project", required=True)
    item.add_argument(
        "--exclude", action="append", default=[], help="extra relative path or shell pattern to omit"
    )
    command("status", "Show the current source revision and local storage usage")
    command("history", "List recent revisions and checkpoint notes")
    item = command("files", "Page through the files at a revision", version=True)
    item.add_argument("--prefix", default="")
    item.add_argument("--offset", type=int, default=0)
    item = command("read", "Read a UTF-8 file", version=True)
    item.add_argument("path")
    item.add_argument("--offset", type=int, default=0)
    item = command("diff", "Compare a file with its previous version or an explicit base", version=True)
    item.add_argument("path")
    item.add_argument("--base")
    item = command("commit", "Atomically write a JSON object of path-to-text entries from stdin")
    item.add_argument("--base", required=True)
    item.add_argument("--note", default="")
    for verb in ("write", "edit", "checkpoint"):
        item = command(verb, "Advance HEAD only if --base still matches")
        item.add_argument("--base", required=True)
        item.add_argument("--note", default="")
        if verb != "checkpoint":
            item.add_argument("path")
        if verb == "edit":
            item.add_argument("--before", required=True)
            item.add_argument("--after", required=True)
        if verb == "write":
            item.add_argument("--text", required=True, help="UTF-8 text or - to read stdin")
    item = command("fork", "Create an independent branch at a revision, with no device", version=True)
    item.add_argument("destination")
    item.add_argument("--from-run", help="branch from a completed Docker run and include its declared outputs")
    item = command("checkout", "Materialize a revision in a new directory", version=True)
    item.add_argument("destination")
    item = command("mcp", "Serve only explicitly authorized paths to an agent, without compute")
    item.add_argument("--read", action="append", default=[])
    item.add_argument("--edit", action="append", default=[])
    item.add_argument(
        "--evidence", action="store_true", help="allow reading saved native screenshots and projected SDK state"
    )
    item = command(
        "exec", "Run an explicit local Docker command after --, with no network or host mounts", version=True
    )
    item.add_argument("--size", choices=("small", "medium"), default="small")
    item.add_argument("--timeout", type=int, default=120)
    item.add_argument("--output", action="append", default=[], help="capture this relative file in run evidence")
    item = command("run", "Build and launch a pinned revision, then return the native device", version=True)
    item.add_argument("--platform", choices=("ios", "android"), required=True)
    item.add_argument("--subdir", default="", help="relative project directory within the revision")
    item.add_argument("--profile", help="iOS build profile from simharbor.json")
    item.add_argument("--package", help="Android application ID")
    item.add_argument("--module", help="Android top-level Gradle application module (default app)")
    item.add_argument("--offline", action="store_true", help="build Android from the prepared Maven snapshot")
    item.add_argument("--touchrig", action="store_true", help="require a live Debug RuntimeKit snapshot")
    item.add_argument("--test", action="store_true", help="also run the project's native test target")
    item.add_argument("--keep", metavar="BOX", help="keep an iOS box for interactive debugging")
    command("runs", "Inspect recent jobs and their source revisions with all devices off")
    item = command("result", "Read a saved receipt or copy an artifact into a new file")
    item.add_argument("run_id")
    item.add_argument("--artifact")
    item.add_argument("--out")
    item = command("apply", "Commit selected Docker outputs only when the input revision is still HEAD")
    item.add_argument("run_id")
    item.add_argument("--base", required=True)
    item.add_argument("--path", action="append", required=True)
    item = command("review", "Export a verified two-device Cutleaf run to a new, offline viewer directory")
    item.add_argument("run_id")
    item.add_argument("--out", required=True)
    item = command("save", "Publish verified agent edits and their acceptance evidence from a retained iOS box")
    item.add_argument("box")
    item.add_argument("--fork", help="publish on a fresh branch from the box's original input revision")


def handle(args, remainder):
    from . import workspace_store as store

    verb = args.workspace_action
    require(verb == "exec" or not remainder, "arguments after -- only for workspace exec")
    name = args.name
    if verb == "init":
        return store.initialize(name, args.project, args.exclude)
    if verb == "mcp":
        from .workspace_mcp import serve

        return serve(name, args.read, args.edit, args.evidence)
    if verb in ("run", "exec"):
        from .workspace_compute import execute

        return execute(args, remainder)
    branch = store.Workspace(name)
    if verb == "review":
        from .lab_snapshot import review

        return review(branch, args.run_id, args.out)
    if verb == "save":
        from .workspace_save import publish

        return publish(branch, args.box, args.fork)
    if verb == "commit":
        raw = sys.stdin.buffer.read(store.TEXT_LIMIT + 1)
        require(len(raw) <= store.TEXT_LIMIT, "JSON changes up to 1 MiB")
        return branch.write_many(args.base, parse_json(raw), args.note)
    if verb == "write":
        text = sys.stdin.read(store.TEXT_LIMIT + 1) if args.text == "-" else args.text
        return branch.commit(args.base, {args.path: text}, note=args.note)
    if verb == "edit":
        return branch.edit(args.base, args.path, args.before, args.after, args.note)
    if verb == "checkpoint":
        return branch.commit(args.base, {}, note=args.note)
    params = {k: v for k, v in vars(args).items() if k not in {"cmd", "workspace_action", "name", "pretty"}}
    return getattr(branch, verb)(**params)
