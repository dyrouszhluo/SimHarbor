"""In-app inspection of a connected Android app, answered only over its existing stream."""

from .android import _match, _target_tool
from .android_stream import _contact, _unavailable, existing
from .android_ui import PACKAGE
from .inspect_app import FIELDS, validate_query


_ANDROID_FIELDS = {
    **FIELDS,
    "key": {**FIELDS["key"], "description": "storage: one preference, <prefs>/<key>."},
    "path": {**FIELDS["path"], "description": "storage, database: file relative to the app data dir."},
    "sql": {**FIELDS["sql"], "format": "multiline"},
}
TOOLS = [
    _target_tool("inspect", "Read a connected Debug app's state (first android stream connect). kind: process "
                 "(memory, CPU), screen, storage, database, network, push. Narrow storage, database and network "
                 "with their fields. Sensitive names are redacted by the app.",
                 {"package": {"type": "string", "minLength": 1}, **_ANDROID_FIELDS}, ("package", "kind")),
]


def handle(name, args, project, home):
    query = {key: args[key] for key in FIELDS.keys() & args.keys()}
    validate_query(query)
    package = _match(args.get("package"), PACKAGE, "package name")
    # Like a stream read, an inspection never wakes up ADB or opens a transport.
    folder = existing(home, args, package)
    if not folder:
        raise _unavailable()
    result = _contact(folder, "inspect", query)
    # ok is explicit: one network request has its own "error" field.
    return {"ok": True, "platform": "android", "serial": args["serial"], "package": package, **result}
