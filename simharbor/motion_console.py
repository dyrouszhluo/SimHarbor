"""Web Animation Watch operations pinned to the host's selected Debug apps."""

from contextlib import contextmanager

from vendor.touchrig.apploop import motion
from vendor.touchrig.apploop.session_protocol import SESSION_ID, SessionError

from . import animation, harmony_device, harmony_watch, motion_compare, motion_fit
from .common import encode, locked
from .errors import Failure, require

HARMONY = "harmony.touchrig."


def _reference(ref):
    require(type(ref) is dict and set(ref) == {"recordingId", "node"}, "recording reference")
    key, node = ref["recordingId"], ref["node"]
    require(type(key) is str and SESSION_ID.fullmatch(key), "recording ID")
    require(type(node) is str and 1 <= len(node) <= 256 and node.isprintable(), "motion target")
    return key, node


class MotionConsole:
    def __init__(self, session, android, target, bundle):
        from .motion_video import ScreenSessions

        require("debug" in session.scopes, "motion tools require debug access")
        self.session = session
        self.screens = ScreenSessions(self)
        state = session.state()
        self.ios = isinstance(state, dict) and "runtime" in state["config"].get("touchrig", [])
        self.android = android if android is not None and android.touchrig_enabled else None
        self.harmony = None
        if target is not None or bundle is not None:
            require(type(target) is str and type(bundle) is str, "--harmony-target and --harmony-bundle")
            with locked("harmony"):
                self.harmony = harmony_device.Device(target, bundle)

    @contextmanager
    def _harmony(self):
        with locked("harmony"):
            self.session.state()
            device = self.harmony
            if device.managed:
                # Live HDC commands also verify the listener. Retained reads can
                # run offline, but must still reject a replaced local instance.
                from .harmony_emulator import Managed

                current = Managed(harmony_device.tools())
                if (current.name, current.state["uuid"]) != device.instance:
                    raise Failure("INSTANCE_CHANGED", "The HarmonyOS device changed. Reopen the console.", 3)
            yield device

    def _load(self, platform, key):
        # Acquire only one platform lock at a time. Read the immutable recording
        # under the same binding checks and locks as that platform's watch.list.
        if platform == "ios" and self.ios:
            with locked(self.session.name):
                return motion_compare.ios_recording(self.session.state(), key)
        if platform == "android" and self.android is not None:
            with self.android._device() as device:
                return motion_compare.android_recording(device, key)
        if platform == "harmony" and self.harmony is not None:
            with self._harmony() as device:
                return motion_compare.harmony_recording(device, key)
        raise Failure("UNAVAILABLE", "Enable Animation Watch for this platform and reopen the console.", 3)

    def _trace(self, platform, ref):
        key, node = _reference(ref)
        try:
            result = motion_compare.trace(self._load(platform, key), platform, node)
        except SessionError as exc:
            raise Failure(exc.code, str(exc), exc.exit_code) from None
        except motion.MotionError as exc:
            raise Failure("WATCH_QUERY_INVALID", str(exc)) from None
        require(len(encode(result).encode()) <= animation.LIMIT, "motion trace up to 2 MiB")
        return motion_compare.validate_trace(result, platform)

    def call(self, op, args):
        if op == "motion.video" or op.startswith("motion.capture."):
            return self.screens.call(op, args)
        if op.startswith(HARMONY) and self.harmony is not None:
            action = op.removeprefix(HARMONY)
            require(action in harmony_watch.DESCRIPTIONS, "HarmonyOS watch action")
            if action in harmony_watch.WRITES:
                require("requestId" in args, "watch requestId")
                require(action == "watch.start" or "recordingId" in args, "active recording ID")
            with self._harmony() as device:
                return harmony_watch.execute(device, action, args, allow_writes=True)
        if op == "motion.trace":
            ref = dict(args)
            platform = ref.pop("platform", None)
            require(type(platform) is str and platform in motion_compare.PLATFORMS, "motion platform")
            return self._trace(platform, ref)
        if op in ("motion.fit", "motion.verify"):
            expected = {"platform", "channel", "reference"}
            if op == "motion.verify":
                expected.add("candidate")
            elif "calibrate" in args:
                expected.add("calibrate")
                require(args["calibrate"] in motion_fit.CLOCKS, "playback clock")
            require(set(args) == expected, "motion fit options")
            platform, channel = args["platform"], args["channel"]
            require(type(platform) is str and platform in motion_compare.PLATFORMS, "motion platform")
            limits = motion_fit.limits_for(channel)
            ref = self._trace(platform, args["reference"])
            other = self._trace(platform, args["candidate"]) if op == "motion.verify" else None
            report, table = motion_fit.evaluate(ref, other, channel, limits)
            table = motion_fit.calibrate(report, table, args.get("calibrate"))
            return motion_fit.bundle(report, table)
        if op == "motion.compare":
            options = dict(args)
            refs = {p: options.pop(p) for p in motion_compare.PLATFORMS if p in options}
            channel = options.pop("channel", "y")
            baseline = options.pop("baseline", None)
            require(
                len(refs) >= 2 and options.keys() <= motion_compare.DEFAULT_LIMITS.keys(), "motion comparison"
            )
            traces = {p: self._trace(p, ref) for p, ref in refs.items()}
            return motion_compare.compare_traces(traces, channel, baseline=baseline, **options)
        raise Failure("UNAVAILABLE", "This local tool is disabled.", 3)
