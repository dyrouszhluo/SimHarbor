"""HarmonyOS NEXT host for explicitly selected, trusted HDC targets."""

from pathlib import Path

from . import harmony_emulator, harmony_watch
from .common import locked, parse_json, write_json
from .errors import require
from .harmony_device import Device, targets
from .harmony_tools import ROOT, build, check_bundle, doctor
from .template_copy import copy_template

WEB = Path("entry/src/main/resources/rawfile/web")


def scaffold(root: Path, name: str, bundle: str):
    """Generate only a native Stage shell. The caller supplies WEB/index.html and its assets."""
    check_bundle(bundle)
    require(isinstance(name, str) and name.strip() and name.isprintable(), "printable application name")
    root = Path(root)
    require(
        not root.is_symlink() and (not root.exists() or (root.is_dir() and not any(root.iterdir()))),
        "empty Harmony project directory",
    )
    copy_template(ROOT / "templates/Harmony", root)
    app = root / "AppScope/app.json5"
    label = root / "AppScope/resources/base/element/string.json"
    manifest = parse_json(app.read_text())
    manifest["app"]["bundleName"] = bundle
    write_json(app, manifest)
    write_json(label, {"string": [{"name": "app_name", "value": name}]})


def register(commands):
    root = commands.add_parser("harmony", help="Build Stage projects and test an explicit HarmonyOS target")
    actions = root.add_subparsers(dest="harmony_action", required=True)
    harmony_emulator.register(actions)
    actions.add_parser("doctor", help="Check local tools without starting HDC")
    actions.add_parser("targets", help="List existing HDC targets and their authorization state")
    p = actions.add_parser("build", help="Build a trusted Stage module and archive a fresh debug HAP")
    p.add_argument("--project", "-p", required=True, type=Path)
    p.add_argument("--module", default="entry")
    p.add_argument("--product", default="default")
    p.add_argument("--target", default="default", help="Hvigor module target")
    p.add_argument("--install-deps", action="store_true", help="Run ohpm install at project and module roots")

    def device(name, description):
        parser = actions.add_parser(name, help=description)
        parser.add_argument("--target", required=True, help="Authorize one exact, connected HDC target ID")
        parser.add_argument("--bundle", required=True, help="Application bundle name")
        return parser

    p = device("touchrig", "Animation Watch for the bound Debug app (HDC API 15+)")
    p.add_argument("operation", choices=list(harmony_watch.DESCRIPTIONS))
    p.add_argument("params", nargs="?", default="{}", metavar="JSON")
    device("status", "Check installation and foreground state")
    for action in ("install", "mcp"):
        if action == "install":
            p = device(action, "Install one matching Stage HAP")
            p.add_argument("--hap", type=Path, required=True)
        else:
            p = device(action, "Serve a bound HarmonyOS MCP session over stdio")
            p.add_argument("--touchrig", action="store_true", help="Expose Debug Animation Watch tools")
            p.add_argument("--read-only", action="store_true", help="Only expose observation tools")
            p.add_argument("--allow-install", type=Path, metavar="HAP", help="Pin one local HAP for installation")
            p.add_argument("--allow-verify", type=Path, metavar="FLOW", help="Pin one local acceptance flow")
        p.add_argument("--replace", action="store_true", help="Permit replacing this installed application")
        p.add_argument(
            "--allow-unsigned-emulator",
            action="store_true",
            help="Allow a debug build named -unsigned.hap on an explicit loopback emulator",
        )
    p = device("launch", "Start an installed ability")
    p.add_argument("--ability", default="EntryAbility")
    device("stop", "Force-stop only this application")
    p = device("logs", "Read recent HiLog messages for the current process")
    p.add_argument("--lines", type=int, default=100)
    p = device("screenshot", "Save a PNG while the app is in front")
    p.add_argument("--out", type=Path)
    device("tree", "Read the foreground application's UITest layout")
    p = device("swipe", "Swipe between screenshot pixels")
    for field in ("x1", "y1", "x2", "y2"):
        p.add_argument("--" + field, type=int, required=True)
    p.add_argument("--velocity", type=int, default=600, help="Swipe speed in pixels/second (200–40000)")
    for action in ("tap", "input"):
        p = device(action, "Tap a control or pixel" if action == "tap" else "Type into an editable control")
        selector = p.add_mutually_exclusive_group(required=True)
        selector.add_argument("--id", dest="target_id")
        selector.add_argument("--label")
        if action == "tap":
            selector.add_argument("--point", type=int, nargs=2, metavar=("X", "Y"))
        else:
            p.add_argument("text")
    p = device("verify", "Run a bounded flow ending in a UI assertion")
    p.add_argument("flow", type=Path)


def handle(args):
    action = args.harmony_action
    if action == "doctor":
        return doctor()
    if action == "mcp":
        from . import harmony_mcp

        return harmony_mcp.main(args)
    with locked("harmony"):
        if action == "emulator":
            return harmony_emulator.handle(args)
        if action == "build":
            return build(args.project, args.module, args.product, args.target, args.install_deps)
        if action == "targets":
            return {"targets": targets()}
        device = Device(args.target, args.bundle)
        if action == "touchrig":
            return harmony_watch.execute(device, args.operation, parse_json(args.params), allow_writes=True)
        if action == "install":
            return device.install(args.hap, args.replace, allow_unsigned_emulator=args.allow_unsigned_emulator)
        if action == "launch":
            return device.launch(args.ability)
        if action == "logs":
            return device.logs(args.lines)
        if action == "screenshot":
            return device.screenshot(args.out)
        if action == "verify":
            return device.verify(args.flow)
        if action == "swipe":
            return device.swipe(args.x1, args.y1, args.x2, args.y2, args.velocity)
        if action in ("tap", "input"):
            if action == "tap" and args.point:
                return device.tap(*args.point)
            selector = {"target": args.target_id} if args.target_id else {"label": args.label}
            if action == "input":
                return device.interact("ui.type", {**selector, "text": args.text})
            return device.interact("ui.tap", selector)
        return {"tree": device.tree, "stop": device.stop, "status": device.status}[action]()
