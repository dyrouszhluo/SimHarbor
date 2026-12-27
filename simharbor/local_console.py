"""Native console extensions, explicitly enabled by the owner at launch. No remote file paths."""

import contextlib
import os
import re
import tempfile
import threading
from pathlib import Path

from . import codex_cli, delivery, host, media_check
from .common import parse_json
from .errors import Failure, require

MAX_MOVIE = 512 * 1024**2
MAX_RECEIPTS = 128


class LocalConsole:
    def __init__(
        self,
        session,
        *,
        android_home=None,
        harmony_target=None,
        harmony_bundle=None,
        movie=None,
        codex=False,
        acceptance=None,
        transfer=False,
    ):
        require("build" in session.scopes, "local tools require build scope")
        self.session = session
        self.android = None
        if movie is not None:
            delivery.validate_name(movie, movie=True)
        self.movie = movie
        self.codex = codex
        self.acceptance = acceptance
        self._planner = threading.Lock()
        self._media = threading.Lock()
        if android_home is not None:
            from .android_console import AndroidConsole

            self.android = AndroidConsole(android_home, movie=movie)
        self.motion = None
        if harmony_target is not None or harmony_bundle is not None or "debug" in session.scopes:
            from .motion_console import MotionConsole

            motion = MotionConsole(session, self.android, harmony_target, harmony_bundle)
            if motion.ios or motion.android or motion.harmony:
                self.motion = motion
        self.transfer = transfer is True and self.android is not None and self.movie is not None
        self._receipts = {}

    def features(self):
        self.session.state()
        media_tools = media_check.available()
        spec = Path(__file__).resolve().parents[1] / "examples/MotionLab/motion.json"
        duration = parse_json(spec.read_text())["durationMs"] if self.motion and spec.is_file() else 800
        return {
            **({"lab": True} if os.environ.get("SIMHARBOR_CUTLEAF_LAB") == "1" else {}),
            "android": self.android is not None,
            **(
                {"motion": True, "screenRecording": bool(media_tools), "motionDurationMs": duration}
                if self.motion
                else {}
            ),
            **({"harmony": True} if self.motion and self.motion.harmony else {}),
            "acceptance": self.acceptance is not None,
            "movie": self.movie,
            "transfer": self.transfer,
            "inspectMovie": bool(self.movie and media_tools),
            "model": codex_cli.MODEL if self.codex else None,
        }

    def screen(self):
        self.session.state()
        require(self.android is not None, "paired Android")
        return self.android.screen()

    @contextlib.contextmanager
    def movie_stream(self, platform):
        from .api import CHUNK, MOTION_VIDEO

        match = MOTION_VIDEO.fullmatch(platform)
        if match:
            with self.screen_file(*match.groups()) as (stream, digest):
                yield os.fstat(stream.fileno()).st_size, digest, iter(lambda: stream.read(CHUNK), b"")
            return

        with contextlib.ExitStack() as handles:
            with self.exported(platform) as (file, digest):
                stream = handles.enter_context(file.open("rb"))
                size = file.stat().st_size
            yield size, digest, iter(lambda: stream.read(CHUNK), b"")

    @contextlib.contextmanager
    def screen_file(self, platform, key):
        self.session.state()
        require(self.motion is not None, "Animation Watch enabled")
        with self.motion.screens.opened(platform, key) as pair:
            yield pair

    @contextlib.contextmanager
    def exported(self, platform):
        require(self.movie and platform in ("ios", "android"), "configured movie and platform")
        self.session.state()
        if not self._media.acquire(blocking=False):
            raise Failure("BUSY", "A movie transfer is in progress.", 3)
        try:
            with tempfile.TemporaryDirectory(prefix="harbor-export-") as tmp:
                if platform == "ios":
                    file = Path(tmp) / self.movie
                    artifact = delivery.pull(self.session, self.movie, file, limit=MAX_MOVIE)
                else:
                    require(self.android is not None, "paired Android")
                    artifact = self.android.action("pull", {})
                    file = Path(artifact["path"])
                    require(
                        file.parent == self.android.home / "android" / "artifacts" and file.resolve() == file,
                        "private Android artifact",
                    )
                try:
                    require(file.is_file() and 8 <= file.stat().st_size <= MAX_MOVIE, "MP4 size")
                    with file.open("rb") as stream:
                        require(stream.read(8)[4:] == b"ftyp", "MP4 header")
                    yield file, artifact["sha256"]
                finally:
                    if platform == "android":
                        file.unlink(missing_ok=True)
        finally:
            self._media.release()

    def _transfer(self, args):
        if not self.transfer:
            raise Failure("UNAVAILABLE", "Movie transfer is disabled.", 3)
        require(
            set(args) == {"platform", "sha256"}
            and args["platform"] in ("ios", "android")
            and type(args["sha256"]) is str
            and re.fullmatch(r"[a-f0-9]{64}", args["sha256"]),
            "source platform and full preview SHA-256",
        )
        source = args["platform"]
        try:
            # The snapshot lock serializes receipt lookup, import and recording.
            with self.exported(source) as (file, digest):
                if digest != args["sha256"]:
                    raise Failure("DOCUMENT_CHANGED", "Export changed.", 3)
                self.session.state()
                return self._import_snapshot(source, file, digest)
        except Failure as exc:
            # Never forward command output, paths or arbitrary failure details.
            message = {
                "DOCUMENT_CHANGED": "Export changed. Reopen the movie before transferring.",
                "MEDIA_UNCONFIRMED": "Check the destination library before another import.",
                "TRANSFER_LIMIT": "Reopen the console before importing more movies.",
                "BUSY": "Another operation is in progress.",
            }.get(exc.code, "Check both bound devices and the exported movie.")
            raise Failure(exc.code, message, 3) from None
        except OSError:
            raise Failure("TRANSFER_FAILED", "Check both devices and the exported movie.", 3) from None

    def _import_snapshot(self, source, file, digest):
        key = (source, digest)
        if key in self._receipts:
            previous = self._receipts[key]
            if previous is None:
                raise Failure("MEDIA_UNCONFIRMED", "Previous import unconfirmed.", 3)
            if source == "ios":
                # Android was not the source, so recheck the paired destination.
                self.android.check_binding()
            return {**previous, "replayed": True}
        # Never evict an earlier receipt and silently duplicate its import.
        if len(self._receipts) >= MAX_RECEIPTS:
            raise Failure("TRANSFER_LIMIT", "Transfer limit reached.", 3)
        self._receipts[key] = None
        try:
            if source == "ios":
                result = {"destination": "android", "name": self.android.import_movie(file)}
            else:
                if host.media(self.session, [file]) != {"imported": 1}:
                    raise Failure("MEDIA_UNCONFIRMED", "Import unconfirmed.", 3)
                result = {"destination": "ios", "name": None}
        except Failure as exc:
            if exc.code == "MEDIA_UNCONFIRMED" or exc.details.get("written") == "unknown":
                raise Failure("MEDIA_UNCONFIRMED", "Import unconfirmed.", 3) from None
            del self._receipts[key]  # Binding or readiness check failed before writing.
            raise
        except OSError:
            raise Failure("MEDIA_UNCONFIRMED", "Import unconfirmed.", 3) from None
        self._receipts[key] = result
        return {**result, "replayed": False}

    def call(self, request):
        require(
            type(request) is dict
            and set(request) == {"op", "args"}
            and type(request["op"]) is str
            and type(request["args"]) is dict,
            "local action",
        )
        op, args = request["op"], request["args"]
        if op == "movie.transfer":
            return self._transfer(args)
        self.session.state()
        if self.motion and op.startswith(("motion.", "harmony.touchrig.")):
            return self.motion.call(op, args)
        if op in ("acceptance.run", "acceptance.status") and self.acceptance is not None:
            require(not args, "host-owned checks")
            return self.acceptance.run() if op == "acceptance.run" else self.acceptance.status()
        if op == "codex.plan" and self.codex:
            require(
                set(args) == {"platform", "text"} and (args["platform"] == "ios" or self.android is not None),
                "platform or instruction",
            )
            if not self._planner.acquire(blocking=False):
                raise Failure("BUSY", "One CLI request is already running.", 3)
            try:
                return codex_cli.plan(args["text"], args["platform"])
            finally:
                self._planner.release()
        if op == "movie.inspect":
            require(set(args) == {"platform", "sha256"}, "movie platform and digest")
            from .media_check import check

            with self.exported(args["platform"]) as (file, digest):
                if digest != args["sha256"]:
                    raise Failure("DOCUMENT_CHANGED", "Export changed. Reopen the new movie to check it.", 3)
                return check(file)
        if op.startswith("android.") and self.android is not None:
            action = op[8:]
            if action == "status":
                require(not args, "device status")
                return self.android.status()
            require(
                action in ("build", "run", "launch", "tap", "swipe", "test", "tree", "logs", "back", "verify"),
                "Android action",
            )
            data = self.android.action(action, args)
            if action == "verify":
                return {**{k: data[k] for k in ("phase", "assertions")}, "steps": len(data["steps"])}
            return {k: v for k, v in data.items() if k not in ("log", "apk", "path", "report", "screen")}
        raise Failure("UNAVAILABLE", "This local tool is disabled.", 3)
