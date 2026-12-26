"""Local APNs fixtures. Only JSON objects cross the device protocol."""

import sys
from pathlib import Path

from .common import encode, parse_json
from .errors import Failure, require

LIMIT = 4096
SOURCE_LIMIT = 65536
TARGET = "Simulator Target Bundle"


def cli_payload(args):
    """Read a fixture only in the local CLI. Never interpret paths inside a payload."""
    if args.alert is not None:
        require(args.alert.strip(), "nonblank --alert")
        alert = {"body": args.alert}
        if args.title is not None:
            require(args.title.strip(), "nonblank --title")
            alert["title"] = args.title
        return {"aps": {"alert": alert}}
    require(args.title is None, "--title requires --alert")
    if args.file == "-":
        raw = sys.stdin.buffer.read(SOURCE_LIMIT + 1)
    elif args.file is not None:
        path = Path(args.file).expanduser()
        require(path.is_file(), "regular .apns or JSON file (or use --file - for stdin)")
        with path.open("rb") as source:
            raw = source.read(SOURCE_LIMIT + 1)
    else:
        raw = args.json.encode()
    require(len(raw) <= SOURCE_LIMIT, "push fixture (maximum 64 KiB before JSON compaction)")
    payload = parse_json(raw)
    require(
        type(payload) is dict and "aps" in payload, "raw APNs object with an aps key, without a payload wrapper"
    )
    return payload


def encoded_payload(payload, bundle=None):
    """Validate common notification fields without discarding custom app keys."""
    require(type(payload) is dict and type(payload.get("aps")) is dict and payload["aps"], "nonempty aps object")
    aps = payload["aps"]
    if "alert" in aps:
        alert = aps["alert"]
        if type(alert) is str:
            require(alert.strip(), "aps.alert text")
        else:
            require(type(alert) is dict and alert, "aps.alert string or object")
            for key in ("body", "title", "subtitle", "loc-key", "title-loc-key", "subtitle-loc-key"):
                if key in alert:
                    require(type(alert[key]) is str, f"aps.alert.{key} string")
    if "badge" in aps:
        require(type(aps["badge"]) is int and aps["badge"] >= 0, "aps.badge nonnegative integer")
    if "sound" in aps:
        sound = aps["sound"]
        require(
            type(sound) is str
            and sound
            or type(sound) is dict
            and type(sound.get("name")) is str
            and sound["name"],
            "aps.sound string or object with name",
        )
    for key in ("mutable-content", "content-available"):
        if key in aps:
            require(type(aps[key]) is int and aps[key] == 1, f"aps.{key} integer 1")
    for key in ("category", "thread-id", "target-content-id"):
        if key in aps:
            require(type(aps[key]) is str, f"aps.{key} string")
    if TARGET in payload:
        require(type(payload[TARGET]) is str and payload[TARGET].strip(), TARGET)
        if bundle is not None and payload[TARGET] != bundle:
            raise Failure(
                "BUNDLE_MISMATCH", "Simulator Target Bundle must match the installed app.", written="none"
            )
    # Xcode's target metadata is not part of the notification transmitted to the app.
    try:
        data = encode({k: v for k, v in payload.items() if k != TARGET}).encode()
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise Failure("INVALID_JSON", "Expected valid JSON in the push payload.", written="none") from None
    if len(data) > LIMIT:
        raise Failure(
            "PUSH_TOO_LARGE",
            "APNs payload exceeds 4096 UTF-8 bytes.",
            size=len(data),
            limit=LIMIT,
            written="none",
        )
    return data
