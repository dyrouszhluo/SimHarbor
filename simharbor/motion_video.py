"""Bound real screen captures to Animation Watch recording IDs and native video timestamps."""

import contextlib
import hashlib
import math
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path

from vendor.touchrig.apploop.session_protocol import SESSION_ID, SessionError, open_private, private_directory

from . import animation, devices, history, media_check, video, watch_session
from .common import atomic, encode, parse_json, run
from .errors import Failure, require

MAX_BYTES = 64 * 1024 * 1024
MAX_FRAMES = 5000
MAX_SECONDS = 26
PLATFORMS = ("ios", "android", "harmony")


def _milliseconds(value):
    try:
        result = round(float(value) * 1000, 4)
    except (TypeError, ValueError, OverflowError):
        result = math.nan
    require(type(value) is not bool and math.isfinite(result), "finite media timestamp")
    return result


def index_movie(path):
    """Do not assume a constant FPS. Decode order differs from display order with B-frames."""
    info = media_check.probe(path)
    require(info["video"] == "h264" and info["audio"] is None, "silent H.264 screen capture")
    require(info["containerDuration"] <= 35, "bounded screen capture")
    packets = parse_json(
        run(
            [
                media_check.tool("ffprobe"),
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "packet=pts_time,duration_time",
                "-read_intervals",
                "%+#" + str(MAX_FRAMES + 1),
                "-of",
                "json",
                *media_check.local_input(path),
            ],
            timeout=20,
        )
    ).get("packets", [])
    require(
        isinstance(packets, list) and 1 < len(packets) <= MAX_FRAMES and all(type(p) is dict for p in packets),
        "bounded video frame count",
    )
    pts = [_milliseconds(p.get("pts_time")) for p in packets]
    last = max(range(len(pts)), key=pts.__getitem__)
    duration = _milliseconds(info["containerDuration"])
    if pts[last] >= duration:
        # ffprobe 6.1 reports the decode span for some variable-rate iOS
        # recordings. A reordered B-frame may be presented much later. Only
        # extend to an explicit end time of the last *presented* packet.
        tail = _milliseconds(packets[last].get("duration_time"))
        require(tail > 0, "positive duration for the last displayed frame")
        duration = round(pts[last] + tail, 4)
    pts.sort()
    require(
        pts[0] == 0 and pts[-1] < duration <= 35000 and all(a < b for a, b in zip(pts, pts[1:])),
        "ordered frame timestamps",
    )
    return {"ptsMs": pts, "durationMs": duration, "width": info["width"], "height": info["height"]}


def prepare(raw, output):
    # Keep the original frames and variable frame rate. Discard audio, Android
    # Winscope clock data, container metadata and any other non-video streams.
    require(raw.is_file() and not raw.is_symlink() and 0 < raw.stat().st_size <= MAX_BYTES, "bounded capture")
    run(
        [
            media_check.tool("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            *media_check.local_input(raw),
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-an",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-movflags",
            "+faststart",
            "-n",
            output,
        ],
        timeout=25,
    )
    require(0 < output.stat().st_size <= MAX_BYTES, "bounded movie")
    return index_movie(output)


def timing(rec, capture, interval):
    """An offset maps trace zero into media time. Never fit the image to the expected curve."""
    left, right = interval
    offset = 1000 * ((left + right) / 2 - capture.begin)
    uncertainty = 500 * (right - left) + (getattr(capture, "uncertainty_ms", None) or 0)
    method = "Recorder ready to watch request midpoint (estimated)"
    if getattr(capture, "method", None) == "snapshot_display":
        method = "HDC snapshot_display / watch request midpoint (estimated)"
        uncertainty += 500 * getattr(capture, "rtt", 0)
    first = getattr(capture, "first_uptime_ms", None)
    if first is not None and getattr(rec, "start_uptime_ms", None) is not None:
        offset = rec.start_uptime_ms - first
        method = "Android elapsedRealtime / screenrecord Winscope"
        uncertainty = None
    elif (
        getattr(capture, "first_epoch_ms", None) is not None and getattr(rec, "start_epoch_ms", None) is not None
    ):
        offset = rec.start_epoch_ms - capture.first_epoch_ms
        method = "HarmonyOS device clock / HDC snapshot_display (estimated)"
        uncertainty = getattr(capture, "uncertainty_ms", None)
    require(math.isfinite(offset) and abs(offset) < 30000, "screen clock")
    return {
        "offsetMs": round(offset, 3),
        "uncertaintyMs": round(uncertainty, 3) if uncertainty is not None else None,
        "method": method,
    }


class ScreenSessions:
    """The browser supplies no paths, commands, serials or media bytes."""

    def __init__(self, motion):
        self.motion = motion
        self.lock = threading.RLock()
        self.active = {}
        self.closed = False

    def folder(self):
        try:
            return private_directory(devices.path_for(self.motion.session.name) / "motion-movies", create=True)
        except SessionError:
            raise Failure("SCREEN_FAILED", "Unsafe recording folder.", 3) from None

    def _binding(self, platform):
        m = self.motion
        if platform == "ios" and m.ios:
            binding = m.session.identity
        elif platform == "android" and m.android:
            binding = m.android.identity
        elif platform == "harmony" and m.harmony:
            binding = [m.harmony.target, m.harmony.bundle, getattr(m.harmony, "instance", None)]
        else:
            raise Failure("UNAVAILABLE", "Pair this platform with Animation Watch.", 3)
        return hashlib.sha256(encode([platform, binding]).encode()).hexdigest()

    def _watch(self, platform, op, params):
        key = secrets.token_hex(16)
        if platform == "ios":
            return self.motion.session.call("touchrig.watch", {"operation": op, **params}, key)
        if platform == "android":
            return self.motion.android.touchrig("watch." + op, {**params, "requestId": key}, allow_writes=True)
        return self.motion.call("harmony.touchrig.watch." + op, {**params, "requestId": key})

    def _capture(self, platform, path):
        if platform == "ios":
            state = self.motion.session.state()
            require((state.get("installed") or {}).get("pid"), "running Debug app")
            # Compare the frame rendered by the app without simctl's black device cutout.
            return video.Capture(state, MAX_SECONDS, destination=path, ignore_mask=True)
        if platform == "android":
            from .android_screen import AndroidCapture

            with self.motion.android._device() as device:
                require(device.state.get("touchrig") is True, "Android Debug opt-in")
                return AndroidCapture(device, path, MAX_SECONDS)
        from .harmony_screen import HarmonyCapture

        with self.motion._harmony() as device:
            return HarmonyCapture(device, path, MAX_SECONDS)

    def call(self, op, args):
        params = dict(args)
        platform = params.pop("platform", None)
        require(platform in PLATFORMS, "screen platform")
        binding = self._binding(platform)
        if op == "motion.video":
            require(set(params) == {"recordingId"}, "screen recording")
            return {"movie": self.metadata(platform, params["recordingId"])}
        if op == "motion.capture.status":
            require(not params, "capture status")
            with self.lock:
                entry = self.active.get(platform)
                return {"recordingId": entry["id"] if entry else None}
        request = params.pop("requestId", None)
        require(type(request) is str and SESSION_ID.fullmatch(request), "screen requestId")
        if op == "motion.capture.start":
            require(set(params) <= {"targets", "region"} and params.get("targets"), "explicit watch targets")
            if platform == "ios":
                from . import rig

                rig.validate("touchrig.watch", {"operation": "start", **params})
            else:
                animation.arguments("start", params)
            require(media_check.available(), "FFmpeg and ffprobe on the Mac")
        else:
            key = params.get("recordingId")
            require(
                op == "motion.capture.stop"
                and set(params) == {"recordingId"}
                and type(key) is str
                and SESSION_ID.fullmatch(key),
                "active screen recording",
            )

        def perform():
            with self.lock:
                require(not self.closed, "active console")
                if op == "motion.capture.start":
                    return self.start(platform, params)
                return self.finish(platform, key)

        return history.execute(self.motion.session.state(), op, {"binding": binding, **params}, request, perform)

    def start(self, platform, params):
        if platform in self.active:
            raise Failure("WATCH_ACTIVE", "Stop the previous screen recording first.", 3)
        work = tempfile.TemporaryDirectory(dir=self.folder())
        raw = Path(work.name) / "native.mp4"
        capture = None
        try:
            capture = self._capture(platform, raw)
            interval = [time.monotonic()]
            token = watch_session.start_interval.set(interval)
            try:
                result = self._watch(platform, "start", {**params, "durationMs": 15000})
            finally:
                watch_session.start_interval.reset(token)
            if len(interval) == 1:
                interval.append(time.monotonic())
            key = result["recordingId"]
            require(
                type(key) is str and SESSION_ID.fullmatch(key) and result["state"] == "recording", "watch receipt"
            )
            timer = threading.Timer(15.1, self.expire, args=(platform, key))
            timer.daemon = True
            self.active[platform] = {
                "id": key,
                "work": work,
                "capture": capture,
                "timer": timer,
                "interval": interval,
            }
            timer.start()
            return {"recordingId": key, "state": "recording"}
        except BaseException:
            if capture is not None:
                self.cancel(capture)
            work.cleanup()
            raise

    @staticmethod
    def cancel(capture):
        with contextlib.suppress(Exception):
            if isinstance(capture, video.Capture):
                capture.stop()
            else:
                capture.cancel()

    def finish(self, platform, key):
        entry = self.active.get(platform)
        if not entry or entry["id"] != key:
            # Automatic stop can race a click. Only a completed, matched capture may be replayed.
            if self.metadata(platform, key):
                return {"recordingId": key, "state": "finished"}
            raise Failure("WATCH_NOT_FOUND", "No matching screen capture. Refresh recordings.", 3)
        self.active.pop(platform)
        entry["timer"].cancel()
        capture = entry["capture"]
        with entry["work"] as directory:
            try:
                report = self._watch(platform, "stop", {"recordingId": key})
                require(report.get("recordingId") == key, "matching watch receipt")
                capture.stop()
            except BaseException:
                self.cancel(capture)
                raise
            try:
                rec = self.motion._load(platform, key)
                output = Path(directory) / "video.mp4"
                index = prepare(Path(directory) / "native.mp4", output)
                sync = timing(rec, capture, entry["interval"])
                require(
                    sync["offsetMs"] < index["durationMs"] and sync["offsetMs"] + rec.times[-1] >= 0,
                    "overlapping watch and screen",
                )
                self.save(platform, key, output, {**index, **sync})
            except (OSError, ValueError, KeyError, Failure, SessionError) as err:
                raise Failure(
                    "SCREEN_FAILED",
                    "Trace saved, but video or its frame timestamps could not be verified. Refresh to load the trace.",
                    3,
                ) from err
        return {"recordingId": key, "state": "finished"}

    def expire(self, platform, key):
        with self.lock:
            if self.active.get(platform, {}).get("id") == key:
                with contextlib.suppress(Failure, OSError, SessionError):
                    self.finish(platform, key)

    def close(self):
        with self.lock:
            self.closed = True
            for entry in self.active.values():
                entry["timer"].cancel()
                self.cancel(entry["capture"])
                entry["work"].cleanup()
            self.active.clear()

    def save(self, platform, key, file, index):
        root = self.folder()
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        target = root / (key + ".mp4")
        file.chmod(0o600)
        os.link(file, target)
        file.unlink()
        try:
            atomic(
                root / (key + ".json"),
                encode(
                    {
                        **index,
                        "sha256": digest,
                        "bytes": target.stat().st_size,
                        "recordingId": key,
                        "platform": platform,
                        "binding": self._binding(platform),
                    }
                ).encode(),
                exclusive=True,
            )
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        clips = [
            f for f in root.glob("*.json") if SESSION_ID.fullmatch(f.stem) and f.is_file() and not f.is_symlink()
        ]
        for old in sorted(clips, key=lambda f: f.stat().st_mtime_ns, reverse=True)[20:]:
            old.unlink(missing_ok=True)
            old.with_suffix(".mp4").unlink(missing_ok=True)

    def metadata(self, platform, key):
        require(type(key) is str and SESSION_ID.fullmatch(key), "screen recordingId")
        binding = self._binding(platform)
        try:
            with os.fdopen(open_private(self.folder() / (key + ".json")), "rb") as f:
                data = parse_json(f.read(128 * 1024))
        except FileNotFoundError:
            return None
        except SessionError:
            raise Failure("SCREEN_FAILED", "Unsafe recording index.", 3) from None
        require(
            type(data) is dict
            and data.pop("binding", None) == binding
            and data.get("platform") == platform
            and data.get("recordingId") == key,
            "bound screen index",
        )
        try:
            self.motion._load(platform, key)
        except SessionError as exc:
            raise Failure(exc.code, str(exc), exc.exit_code) from None
        return data

    @contextlib.contextmanager
    def opened(self, platform, key):
        meta = self.metadata(platform, key)
        if not meta:
            raise Failure("WATCH_NOT_FOUND", "No video for this recording.", 3)
        try:
            with os.fdopen(open_private(self.folder() / (key + ".mp4")), "rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                require(0 < size <= MAX_BYTES and size == meta["bytes"], "screen recording size")
                digest = hashlib.sha256(stream.read(MAX_BYTES + 1)).hexdigest()
                require(digest == meta["sha256"], "unchanged video")
                stream.seek(0)
                yield stream, digest
        except (FileNotFoundError, SessionError):
            raise Failure("WATCH_NOT_FOUND", "The screen recording was removed.", 3) from None
