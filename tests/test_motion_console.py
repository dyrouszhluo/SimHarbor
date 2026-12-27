"""The browser chooses retained recordings, never a device, a local path or a raw trace."""

import hashlib
import http.client
import json
import threading
import time
from contextlib import ExitStack, closing
from types import SimpleNamespace
from unittest.mock import Mock, patch

from simharbor import (
    animation,
    api,
    cli,
    devices,
    gateway,
    harmony_device,
    harmony_watch,
    host,
    motion_compare,
    motion_video,
)
from simharbor.common import atomic, encode, mkdir, write_json
from simharbor.console_relay import HostConsole, RemoteConsole
from simharbor.errors import Failure
from simharbor.local_console import LocalConsole
from simharbor.session import Session
from tests.base import Case
from tests.test_animation_watch import KEY, NAME, Probe, data, recording
from tests.test_ios_touchrig import recording as ios_recording

TARGET = "127.0.0.1:15001"
BUNDLE = "dev.simharbor.motionlab"
HARMONY = "harmony.touchrig."
REF = {"recordingId": KEY, "node": NAME}
IOS = {"recordingId": KEY, "node": "panel"}
PAIR = {"android": REF, "ios": IOS}
TRIO = {**PAIR, "harmony": REF}


class MotionConsoleCase(Case):
    def setUp(self):
        super().setUp()
        hdc = patch.object(harmony_device, "hdc_path", return_value="/fake/hdc")
        hdc.start()
        self.addCleanup(hdc.stop)
        self.state["config"]["touchrig"] = ["runtime"]
        devices.save(self.state)
        self.box = host.bound("alpha")
        self.android = self.root / "other-home"
        self.avd = {
            "avd": "harbor_" + "b" * 16,
            "project": str(self.root),
            "package": "dev.example.test",
            "touchrig": True,
            "port": 5586,
            "serverPort": 5201,
        }
        self.avd_file = self.android / "android" / "device.json"
        base = mkdir(self.avd_file.parent / self.avd["avd"])
        (base / ".owner").write_text(self.avd["avd"])
        write_json(self.avd_file, self.avd)
        self.archive = animation.Recordings(base / "animation-watch", "android")
        self.local = LocalConsole(
            self.box, android_home=self.android, harmony_target=TARGET, harmony_bundle=BUNDLE
        )

    def call(self, op, **args):
        return self.local.call({"op": op, "args": args})

    def seed(self):
        self.archive.save(data(recording()), KEY, [NAME])
        harmony = animation.Recordings(harmony_watch.directory(TARGET, BUNDLE), "harmony")
        harmony.save(data(recording()), KEY, [NAME])
        header, first, _, end = map(json.loads, ios_recording(KEY).splitlines())
        frames = [first]
        for i, y in enumerate([0, -10, 20, 80, 160, 160], 1):
            pos = {"pos": [15, 35 + y]}
            frames.append({"type": "frame", "i": i, "t": i * 16, "set": [{"n": 1, "m": pos, "q": pos}]})
        end.update(samples=7, changedFrames=5, t=96)
        raw = "".join(encode(row) + "\n" for row in [header, *frames, end])
        atomic(mkdir(devices.path_for("alpha") / "watch") / (KEY + ".jsonl"), raw.encode())


class MotionConsoleTests(MotionConsoleCase):
    def test_fit_and_verify_only_bound_archives_no_host_paths(self):
        key = "b" * 32
        sample = [0, *range(0, 161, 10), 160]
        for identity in (KEY, key):
            self.archive.save(data(recording(identity, values=sample)), identity, [NAME])
        args = {"platform": "android", "reference": REF, "channel": "y"}
        fitted = self.call("motion.fit", **args)
        self.assertEqual(fitted["report"]["outcome"], "passed")
        self.assertEqual(fitted["report"]["model"]["family"], "linear")
        self.assertEqual(fitted["playback"]["durationMs"], 256)
        self.assertEqual(len(fitted["sources"]), 3)
        self.assertIn("SimHarbor", fitted["html"])
        self.assertNotIn(str(self.root), fitted["html"])
        calibrated = self.call("motion.fit", **args, calibrate="display")
        self.assertEqual(calibrated["report"]["calibration"]["clock"], "display")
        self.assertEqual(calibrated["report"]["model"], fitted["report"]["model"])
        self.assertEqual(calibrated["report"]["calibration"]["knots"], len(calibrated["playback"]["progress"]))
        self.raises("INVALID_ARGUMENT", self.call, "motion.fit", calibrate="custom", **args)
        other = {**REF, "recordingId": key}
        result = self.call("motion.verify", candidate=other, **args)
        self.assertEqual(result["report"]["outcome"], "passed")
        self.assertEqual(result["sources"], {})
        self.assertIsNone(result["playback"])
        self.raises("INVALID_ARGUMENT", self.call, "motion.verify", candidate=REF, **args)
        for change in (
            {"out": "/tmp"},
            {"candidate": other},
            {"reference": {"samples": []}},
            {"reference": {**REF, "path": "anything"}},
            {"platform": []},
            {"channel": {}},
        ):
            self.raises("INVALID_ARGUMENT", self.call, "motion.fit", **{**args, **change})

    def test_short_recordings_do_not_export_functions_or_claim_success(self):
        self.seed()
        reply = self.call("motion.fit", platform="ios", reference=IOS, channel="y")
        self.assertEqual(reply["report"]["outcome"], "inconclusive")
        self.assertEqual(reply["sources"], {})
        self.assertIsNone(reply["html"])
        self.assertIsNone(reply["playback"])

    def test_ios_watch_captures_the_framebuffer_without_device_cutout(self):
        state = {**self.state, "installed": {"pid": 1}}
        movies = self.local.motion.screens
        with (
            patch.object(self.local.motion.session, "state", return_value=state),
            patch.object(motion_video.video.subprocess, "Popen", side_effect=OSError) as spawn,
        ):
            path = self.root / "clip.mp4"
            with self.assertRaises(OSError):
                movies._capture("ios", path)
            self.assertIn("--mask=ignored", spawn.call_args.args[0])
            with self.assertRaises(OSError):
                motion_video.video.Capture(state, 1, destination=path)
            self.assertNotIn("--mask=ignored", spawn.call_args.args[0])

    def test_serve_opts_into_one_harmony_app_and_respects_scopes(self):
        parser = cli.parser()

        def serve(*args):
            with patch.object(gateway, "serve") as run:
                cli.handle(parser.parse_args(["serve", "alpha", *args]), [])
                return run.call_args.kwargs["local"]

        self.assertIsNone(serve("--device-only"))
        self.assertNotIn("harmony", serve().features())
        self.assertTrue(serve().features()["motion"])
        self.raises("INVALID_ARGUMENT", serve, "--harmony-target", TARGET)
        self.raises("INVALID_ARGUMENT", serve, "--harmony-bundle", BUNDLE)
        self.raises("INVALID_ARGUMENT", serve, "--harmony-target", "any", "--harmony-bundle", BUNDLE)
        flags = ["--harmony-target", TARGET, "--harmony-bundle", BUNDLE]
        self.raises("INVALID_ARGUMENT", serve, "--device-only", *flags)
        limited = Session("alpha", scopes={"device", "build"})
        self.raises("INVALID_ARGUMENT", LocalConsole, limited, harmony_target=TARGET, harmony_bundle=BUNDLE)
        self.assertNotIn("motion", LocalConsole(limited).features())
        for local in (serve(*flags), serve("--android-home", str(self.android), *flags), serve()):
            features = local.features()
            self.assertNotIn(TARGET, encode(features))
            self.assertNotIn(BUNDLE, encode(features))
            self.assertTrue(features["motion"])
            self.assertEqual(features.get("harmony", False), bool(local.motion.harmony))
            with patch.object(gateway, "check_port"), patch.object(gateway, "relay") as relay:
                gateway.serve(self.box, 7411, True, local=local)
                self.assertIs(relay.call_args.kwargs["local"], local)

    def test_harmony_web_writes_have_receipts_and_retained_playback(self):
        probe = Probe()
        args = {"requestId": "1" * 32, "targets": [NAME]}
        with patch.object(harmony_watch, "HarmonyProbe", return_value=probe) as attach:
            start = self.call(HARMONY + "watch.start", **args)
            self.assertEqual(attach.call_args.args[0].target, TARGET)
            self.assertEqual(attach.call_args.args[0].bundle, BUNDLE)
            self.assertEqual(start, self.call(HARMONY + "watch.start", **args))
            self.raises("REQUEST_CONFLICT", self.call, HARMONY + "watch.start", **{**args, "targets": []})
            key = {"recordingId": start["recordingId"]}
            self.assertEqual(self.call(HARMONY + "watch.status", **key)["state"], "recording")
            self.call(HARMONY + "watch.animate", **key, scene="sheet", requestId="2" * 32)
            stop = self.call(HARMONY + "watch.stop", **key, requestId="3" * 32)
            self.assertEqual(stop, self.call(HARMONY + "watch.stop", **key, requestId="3" * 32))
            self.assertEqual([x["operation"] for x in probe.sent], ["start", "animate", "stop"])
        self.assertEqual(self.call(HARMONY + "watch.list")["recordings"][0]["recordingId"], key["recordingId"])
        self.assertEqual(self.call(HARMONY + "watch.report", **key)["samples"], 7)
        self.assertEqual(self.call(HARMONY + "watch.frames", **key, node=NAME)["id"], NAME)
        self.assertTrue(self.call(HARMONY + "watch.tree", **key, atMs=0)["nodes"])
        trace = self.call("motion.trace", platform="harmony", node=NAME, **key)
        self.assertEqual(trace["samples"][2]["value"]["y"], -10)
        checks = [{"type": "noReversal", "node": NAME, "id": "direction", "channel": "y"}]
        self.assertEqual(self.call(HARMONY + "motion", **key, checks=checks)["outcome"], "failed")

    def test_three_stores_match_cli_and_two_tracks_do_not_certify_three(self):
        self.seed()
        paths = []
        for platform, ref in TRIO.items():
            trace = self.call("motion.trace", platform=platform, **ref)
            path = self.root / (platform + ".json")
            write_json(path, trace)
            paths.extend(["--" + platform, str(path)])
        args = cli.parser().parse_args(["motion-compare", *paths, "--distance", "1"])
        report = self.call("motion.compare", **TRIO, distance=1)
        self.assertEqual(report, motion_compare.compare(args))
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["tracks"]["ios"]["startMs"], 16)
        self.assertEqual(self.call("motion.compare", **PAIR)["outcome"], "inconclusive")
        other = "f" * 32
        self.archive.save(data(recording(other, (0, 0, 40, 80, 120, 160, 160))), other, [NAME])
        result = self.call("motion.compare", **{**TRIO, "android": {**REF, "recordingId": other}})
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["pairs"][0]["reasons"], ["curve"])

    def test_cannot_rebind_write_without_receipt_or_choose_paths(self):
        self.seed()
        disabled = LocalConsole(self.box)
        self.raises("UNAVAILABLE", disabled.call, {"op": HARMONY + "watch.list", "args": {}})
        self.raises("UNAVAILABLE", disabled.call, {"op": "motion.compare", "args": TRIO})
        for op, args in (
            (HARMONY + "watch.start", {}),
            (HARMONY + "watch.start", {"requestId": "../x"}),
            (HARMONY + "watch.stop", {"requestId": KEY}),
            (HARMONY + "watch.animate", {"requestId": KEY, "scene": "sheet"}),
            (HARMONY + "watch.list", {"target": TARGET}),
            (HARMONY + "watch.list", {"bundle": BUNDLE}),
            (HARMONY + "launch", {}),
            ("motion.trace", {"platform": "android", **REF, "path": "/tmp"}),
            ("motion.trace", {"platform": "ios", **IOS, "recordingId": "../x"}),
            ("motion.trace", {"platform": "harmony", **REF, "node": []}),
            ("motion.compare", {"ios": IOS}),
            ("motion.compare", {**TRIO, "ios": {"samples": []}}),
            ("motion.compare", {**TRIO, "html": "/tmp/report"}),
            ("motion.compare", {**PAIR, "channel": "other"}),
            ("motion.compare", {**PAIR, "durationMs": True}),
            ("motion.compare", {**PAIR, "curve": "0.08"}),
            ("motion.compare", {**PAIR, "maxGapMs": 0}),
            ("motion.compare", {**PAIR, "distance": -1}),
        ):
            with self.subTest(op=op, args=args):
                self.raises("INVALID_ARGUMENT", self.call, op, **args)

    def test_managed_harmony_binding_is_rechecked_for_offline_reads(self):
        self.seed()
        paths = {"hdc": "/fake/hdc"}
        with (
            patch.object(harmony_device, "tools", return_value=paths),
            patch("simharbor.harmony_emulator.Managed") as managed,
        ):
            device = managed.return_value
            device.name = "Harbor" + "1" * 16
            device.state = {"uuid": "first"}
            device.status.return_value = {"target": TARGET}
            self.local = LocalConsole(self.box, harmony_target="@managed", harmony_bundle=BUNDLE)
            device.status.reset_mock()
            self.assertEqual(self.call("motion.trace", platform="harmony", **REF)["unit"], "vp")
            device.status.assert_not_called()
            device.state["uuid"] = "second"
            self.raises("INSTANCE_CHANGED", self.call, HARMONY + "watch.list")
            self.raises("INSTANCE_CHANGED", self.call, "motion.trace", platform="harmony", **REF)

    def test_revocation_and_changed_instances_block_stored_reads(self):
        self.seed()
        write_json(self.avd_file, {**self.avd, "touchrig": False})
        self.raises("SDK_DISABLED", self.call, "motion.trace", platform="android", **REF)
        write_json(self.avd_file, {**self.avd, "package": "dev.example.changed"})
        self.raises("UNOWNED_DEVICE", self.call, "motion.trace", platform="android", **REF)
        self.state["config"]["touchrig"] = []
        devices.save(self.state)
        self.raises("SDK_DISABLED", self.call, "motion.trace", platform="ios", **IOS)
        self.sandbox("alpha")
        self.raises("INSTANCE_CHANGED", self.call, HARMONY + "watch.list")

    def test_authenticated_console_and_docker_relay(self):
        self.seed()
        relay = HostConsole(self.local)
        self.addCleanup(relay.close)
        with api.Server(("127.0.0.1", 0), "token", None, local=self.local) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for server.local in (self.local, RemoteConsole(relay)):
                    for token in ("wrong", "token"):
                        client = http.client.HTTPConnection(*server.server_address, timeout=5)
                        request = {"op": "motion.compare", "args": TRIO}
                        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
                        client.request("POST", "/local/action", encode(request), headers=headers)
                        reply = client.getresponse()
                        result = json.loads(reply.read())
                        self.assertEqual(reply.status, 200 if token == "token" else 401)
                        self.assertNotIn(str(self.root), encode(result))
                        if token == "token":
                            self.assertEqual(result["data"]["outcome"], "passed")
                        client.close()
            finally:
                server.shutdown()


class ScreenRecordingTests(MotionConsoleCase):
    def setUp(self):
        super().setUp()
        self.seed()
        self.screens = self.local.motion.screens
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.addCleanup(self.screens.close)
        self.available = stack.enter_context(
            patch.object(motion_video.media_check, "available", return_value=True)
        )
        self.capture = SimpleNamespace(begin=time.monotonic(), stop=Mock(), cancel=Mock())
        self.native = stack.enter_context(patch.object(self.screens, "_capture", return_value=self.capture))
        self.watch = stack.enter_context(patch.object(self.screens, "_watch"))
        self.watch.side_effect = [
            {"recordingId": KEY, "state": "recording"},
            {"recordingId": KEY, "state": "finished"},
        ]
        self.clip = b"x" * api.CHUNK + b"end"

        def prepare(raw, output):
            output.write_bytes(self.clip)
            return {"ptsMs": [0, 12, 55], "durationMs": 15000, "width": 440, "height": 952}

        self.prepare = stack.enter_context(patch.object(motion_video, "prepare", side_effect=prepare))

    def start(self, request="1" * 32):
        return self.call("motion.capture.start", platform="harmony", targets=[NAME], requestId=request)

    def stop(self, key=KEY, request="2" * 32):
        return self.call("motion.capture.stop", platform="harmony", recordingId=key, requestId=request)

    def status(self):
        return self.call("motion.capture.status", platform="harmony")["recordingId"]

    def movie(self):
        return self.call("motion.video", platform="harmony", recordingId=KEY)["movie"]

    def test_capture_receipts_and_wrong_stop_preserve_active_watch(self):
        self.assertIsNone(self.movie())
        self.assertEqual(self.start()["recordingId"], KEY)
        self.watch.assert_called_once_with("harmony", "start", {"targets": [NAME], "durationMs": 15000})
        self.assertTrue(self.start()["replayed"])
        self.raises("WATCH_ACTIVE", self.start, "3" * 32)
        self.raises("REQUEST_CONFLICT", self.stop, KEY, "1" * 32)
        self.raises("WATCH_NOT_FOUND", self.stop, "f" * 32, "4" * 32)
        self.assertEqual(self.status(), KEY)
        self.capture.stop.assert_not_called()
        self.assertEqual(self.stop()["state"], "finished")
        self.assertTrue(self.stop()["replayed"])
        self.assertIsNone(self.status())
        self.native.assert_called_once()
        self.capture.stop.assert_called_once()
        self.assertEqual([call.args[1] for call in self.watch.call_args_list], ["start", "stop"])
        self.assertFalse(self.native.call_args.args[1].parent.exists())
        movie = self.movie()
        self.assertEqual(movie["ptsMs"], [0, 12, 55])
        self.assertEqual(movie["sha256"], hashlib.sha256(self.clip).hexdigest())
        self.assertNotIn("binding", movie)

    def test_capture_regions_reach_each_watch_and_bind_the_receipt(self):
        self.watch.side_effect = None
        self.watch.return_value = {"recordingId": KEY, "state": "recording"}
        for index, platform in enumerate(("ios", "android", "harmony"), 1):
            with self.subTest(platform=platform):
                targets = ["lab-sheet" if platform == "ios" else "lab-scroll"]
                region = [0.1, 0.2, 0.8, 0.7]
                args = {"platform": platform, "requestId": str(index) * 32, "targets": targets, "region": region}
                self.call("motion.capture.start", **args)
                self.watch.assert_called_with(
                    platform, "start", {"targets": targets, "region": region, "durationMs": 15000}
                )
                self.assertTrue(self.call("motion.capture.start", **args)["replayed"])
                self.raises(
                    "REQUEST_CONFLICT", self.call, "motion.capture.start", **{**args, "region": [0, 0, 1, 1]}
                )
        self.assertEqual(self.native.call_count, 3)

    def test_bad_capture_region_never_starts_screen_recording(self):
        for platform in ("ios", "android", "harmony"):
            for region in (
                None,
                [],
                "1,1",
                [0, 0, 1],
                [0, 0, 1, 1, 1],
                [0, 0, 1, False],
                [0, "0", 1, 1],
                [0, -0.1, 1, 1],
                [0, 0, 0, 1],
                [0, 0, 1, 0],
                [0.3, 0, 0.8, 1],
                [0, 0.3, 1, 0.8],
            ):
                with self.subTest(platform=platform, region=region):
                    self.raises(
                        "INVALID_ARGUMENT",
                        self.call,
                        "motion.capture.start",
                        platform=platform,
                        targets=[NAME],
                        requestId=KEY,
                        region=region,
                    )
        self.native.assert_not_called()
        self.watch.assert_not_called()

    def test_automatic_finish_and_late_button_press_finalize_once(self):
        self.start()
        self.screens.expire("harmony", "b" * 32)
        self.assertEqual(self.status(), KEY)
        self.screens.expire("harmony", KEY)
        self.assertIsNone(self.status())
        self.assertEqual(self.stop()["state"], "finished")
        self.capture.stop.assert_called_once()
        self.prepare.assert_called_once()

    def test_explicit_capture_arguments_and_tools_required(self):
        start = {"platform": "harmony", "targets": [NAME], "requestId": "1" * 32}
        for bad in ({"targets": []}, {"requestId": None}, {"path": "../file"}, {"platform": "other"}):
            self.raises("INVALID_ARGUMENT", self.call, "motion.capture.start", **{**start, **bad})
        self.raises("INVALID_ARGUMENT", self.call, "motion.video", platform="ios", recordingId="../movie")
        self.available.return_value = False
        self.assertFalse(self.local.features()["screenRecording"])
        self.raises("INVALID_ARGUMENT", self.start)
        self.native.assert_not_called()

    def test_rejected_watch_and_closed_console_cancel_and_remove_private_work(self):
        self.watch.side_effect = [Failure("WATCH_ACTIVE", "busy"), {"state": "recording", "recordingId": KEY}]
        self.raises("WATCH_ACTIVE", self.start)
        self.assertIsNone(self.status())
        self.assertFalse(self.native.call_args.args[1].parent.exists())
        self.start("3" * 32)
        self.screens.close()
        self.assertIsNone(self.status())
        self.assertEqual(self.capture.cancel.call_count, 2)
        self.assertFalse(self.native.call_args.args[1].parent.exists())
        self.assertIsNone(self.movie())

    def test_failed_video_index_keeps_trace_without_attaching_a_clip(self):
        self.start()
        self.prepare.side_effect = ValueError("bad movie")
        self.raises("SCREEN_FAILED", self.stop)
        self.assertIsNone(self.status())
        self.assertIsNone(self.movie())
        self.assertTrue(self.call("motion.trace", platform="harmony", **REF)["samples"])
        self.assertFalse(self.native.call_args.args[1].parent.exists())

    def test_clip_checks_application_binding_digest_and_private_permissions(self):
        self.start()
        self.stop()
        other = LocalConsole(self.box, harmony_target=TARGET, harmony_bundle="dev.example.other")
        request = {"op": "motion.video", "args": {"platform": "harmony", "recordingId": KEY}}
        self.raises("INVALID_ARGUMENT", other.call, request)
        self.raises("INVALID_ARGUMENT", self.call, "motion.video", platform="ios", recordingId=KEY)
        clip = self.screens.folder() / (KEY + ".mp4")
        self.assertEqual(clip.stat().st_mode & 0o777, 0o600)
        clip.write_bytes(b"y" * len(self.clip))

        def read():
            with self.local.screen_file("harmony", KEY) as (stream, _):
                return stream.read()

        self.raises("INVALID_ARGUMENT", read)
        clip.write_bytes(self.clip)
        clip.chmod(0o644)
        self.raises("WATCH_NOT_FOUND", read)
        clip.chmod(0o600)
        (harmony_watch.directory(TARGET, BUNDLE) / (KEY + ".json")).unlink()
        self.raises("WATCH_NOT_FOUND", read)

    def test_authenticated_local_and_relay_stream_the_same_verified_chunks(self):
        self.start()
        self.stop()
        relay = HostConsole(self.local)
        self.addCleanup(relay.close)
        url = "/local/motion/harmony/" + KEY + ".mp4"

        def get(path, token, status):
            with closing(http.client.HTTPConnection(*server.server_address, timeout=5)) as client:
                client.request("GET", path, headers={"Authorization": "Bearer " + token})
                reply = client.getresponse()
                self.assertEqual(reply.status, status)
                body = reply.read()
                if status != 200:
                    self.assertFalse(json.loads(body)["ok"])
                    return
                self.assertEqual(body, self.clip)
                self.assertEqual(reply.getheader("Content-Type"), "video/mp4")
                self.assertEqual(reply.getheader("ETag"), '"' + self.movie()["sha256"] + '"')
                self.assertEqual(reply.getheader("Cache-Control"), "no-store")

        with api.Server(("127.0.0.1", 0), "token", None, local=self.local) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for server.local in (self.local, RemoteConsole(relay)):
                    get(url, "bad", 401)
                    get(url + "?file=other", "token", 404)
                    get(url, "token", 200)
            finally:
                server.shutdown()
        self.assertFalse(relay.opened)

    def test_presentation_order_is_not_decode_order_or_a_fixed_rate(self):
        path = self.root / "input.mp4"
        path.write_bytes(b"fixture")
        info = {"video": "h264", "audio": None, "containerDuration": 0.2, "width": 440, "height": 952}
        with (
            patch.object(motion_video.media_check, "probe", return_value=info),
            patch.object(motion_video.media_check, "tool", return_value="ffprobe"),
            patch.object(motion_video, "run") as run,
        ):

            def packets(*times):
                return encode({"packets": [{"pts_time": str(t)} for t in times]})

            run.return_value = packets(0, 0.108123, 0.017, 0.033)
            self.assertEqual(motion_video.index_movie(path)["ptsMs"], [0, 17, 33, 108.123])
            for timestamps in ((0, 0.017, 0.017), (0, 0.2), (-0.01, 0)):
                run.return_value = packets(*timestamps)
                self.raises("INVALID_ARGUMENT", motion_video.index_movie, path)

    def test_short_ffprobe_decode_span_uses_the_last_presentation_packet_duration(self):
        path = self.root / "ios.mp4"
        path.write_bytes(b"fixture")
        info = {"video": "h264", "audio": None, "containerDuration": 1.661667, "width": 440, "height": 952}
        frames = [
            {"pts_time": "0.000000", "duration_time": "0.016667"},
            {"pts_time": "3.723333", "duration_time": "0.016667"},
            {"pts_time": "1.611667", "duration_time": "0.005000"},
        ]
        with (
            patch.object(motion_video.media_check, "probe", return_value=info),
            patch.object(motion_video.media_check, "tool", return_value="ffprobe"),
            patch.object(motion_video, "run") as run,
        ):
            run.return_value = encode({"packets": frames})
            index = motion_video.index_movie(path)
            self.assertIn("packet=pts_time,duration_time", run.call_args.args[0])
            self.assertEqual(index["durationMs"], 3740)
            self.assertEqual(index["ptsMs"], [0, 1611.667, 3723.333])
            for duration in ("0", "nan", "-0.1", "inf", "32", True, None):
                frames[1]["duration_time"] = duration
                run.return_value = encode({"packets": frames})
                self.raises("INVALID_ARGUMENT", motion_video.index_movie, path)
            frames[1].pop("duration_time")
            run.return_value = encode({"packets": frames})
            self.raises("INVALID_ARGUMENT", motion_video.index_movie, path)

    def test_clock_fields_are_optional_bounded_and_platform_specific(self):
        for platform, field in (("android", "startUptimeMs"), ("harmony", "startEpochMs")):
            other = "android" if platform == "harmony" else "harmony"
            raw = data({**recording(), field: 1234})
            self.raises("MOTION_RECORDING_INVALID", animation.decode, raw, KEY, other)
            for bad in (True, -1, 10**13 + 1, None, "1234"):
                invalid = data({**recording(), field: bad})
                self.raises("MOTION_RECORDING_INVALID", animation.decode, invalid, KEY, platform)
        invalid = data({**recording(), "startEpochMs": 0})
        self.raises("MOTION_RECORDING_INVALID", animation.decode, invalid, KEY, "harmony")

    def test_device_clock_takes_priority_over_host_bracket_when_available(self):
        rec = animation.decode(data({**recording(), "startUptimeMs": 3210.25}), KEY, "android")
        capture = SimpleNamespace(first_uptime_ms=3111.75, begin=1)
        self.assertEqual(motion_video.timing(rec, capture, [2, 3])["offsetMs"], 98.5)

        rec = animation.decode(data({**recording(), "startEpochMs": 1700000000123}), KEY, "harmony")
        capture = SimpleNamespace(
            first_epoch_ms=1700000000000, begin=1, uncertainty_ms=41, method="snapshot_display"
        )
        sync = motion_video.timing(rec, capture, [2, 3])
        self.assertEqual(sync["offsetMs"], 123)
        self.assertEqual(sync["uncertaintyMs"], 41)
        self.assertIn("HarmonyOS device clock", sync["method"])

        legacy = animation.decode(data(recording()), KEY, "harmony")
        fallback = motion_video.timing(legacy, capture, [2, 3])
        self.assertEqual(fallback["offsetMs"], 1500)
        self.assertEqual(fallback["uncertaintyMs"], 541)
