"""Native console extensions, explicitly enabled by the owner at launch. No remote file paths."""

import contextlib
import tempfile
import threading
from pathlib import Path

from . import codex_cli, delivery, media_check
from .errors import Failure, require

MAX_MOVIE = 512 * 1024**2


class LocalConsole:
    def __init__(self, session, *, android_home=None, movie=None, codex=False, acceptance=None):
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

    def features(self):
        self.session.state()
        media_tools = media_check.available()
        return {
            "android": self.android is not None,
            "acceptance": self.acceptance is not None,
            "movie": self.movie,
            "inspectMovie": bool(self.movie and media_tools),
            "model": codex_cli.MODEL if self.codex else None,
        }

    def screen(self):
        self.session.state()
        require(self.android is not None, "paired Android")
        return self.android.screen()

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

    def call(self, request):
        self.session.state()
        require(
            type(request) is dict
            and set(request) == {"op", "args"}
            and type(request["op"]) is str
            and type(request["args"]) is dict,
            "local action",
        )
        op, args = request["op"], request["args"]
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
