"""Offline scheduler contracts. The queue validates receipts, without running a device or decoding media."""

import hashlib
import os
import sys
from unittest.mock import patch

from simharbor import cloud_access as access
from simharbor import cloud_jobs as jobs
from simharbor import cloud_queue as queue
from simharbor import cloud_runners, workspace_store
from simharbor.cloud_dispatch import dispatch
from simharbor.common import encode, parse_json
from tests.base import Case

APP = "dev.simharbor.cutleaf"
STAGE = {"kind": "harmony", "package": "dev.example.stage"}
PNG = b"\x89PNG\r\n\x1a\n"
PLATFORMS = {"ios": "lldb-dap", "android": "jdi-jdwp", "harmony": "ark-cdp"}
STEPS = [
    {"op": "ui.tap", "args": {"target": "save"}},
    {"op": "ui.wait", "args": {"target": "count", "label": "1", "timeoutMs": 5000}},
]


def data(value):
    return encode(value).encode()


def call(grant, operation, **args):
    return dispatch(access.authenticate(grant["token"]), {"op": operation, "args": args})


def suite(kind):
    spec = {"kind": kind, "suite": "cutleaf-v1", "subdir": kind, "debug": True, "touchrig": kind != "harmony"}
    if kind != "ios":
        spec["package"] = APP
    return spec


def pause(kind):
    evidence = {
        "backend": PLATFORMS[kind],
        "state": "stopped",
        "threads": 1,
        "frames": [{"name": "main"}],
        "variables": None,
        "resumed": True,
        "detached": True,
    }
    if kind != "ios":
        evidence["forwardRemoved"] = True
    if kind == "harmony":
        evidence["frames"] = [{"name": "func_main_0", "file": "EntryAbility.ts", "line": 3}]
    return evidence


def receipt(kind):
    state = {"durationMs": 3750, "parts": 2, "speedPercent": 200, "mono": True, "square": True}
    movie = b"test export"
    media = {
        "video": "h264",
        "audio": "aac",
        "width": 720,
        "height": 720,
        "duration": 3.75,
        "audioDuration": 3.75,
        "containerDuration": 3.75,
    }
    accepted = {
        "suite": "cutleaf-v1",
        "checks": dict.fromkeys(jobs.MEDIA_CHECKS, True),
        "state": state,
        "media": media,
        "speedMs": 4571,
        "sourceSha256": "b" * 64,
        "sha256": hashlib.sha256(movie).hexdigest(),
    }
    proof = pause(kind)
    report = {
        "phase": "verified",
        "launched": True,
        "released": True,
        "debug": jobs.debug_summary(proof),
        "acceptance": accepted,
        "flow": {"steps": 22, "assertions": 9},
    }
    files = dict.fromkeys(("screen.png", "timeline.png", "export.png"), PNG)
    files.update({"Cutleaf.mp4": movie, "debug.json": data(proof)})
    if kind == "harmony":
        report.update(builder="hvigor", hapSha256="a" * 64, bundle=APP)
        files["state.json"] = data(
            dict(state, seq=8, exports=1, brightness=0, previewReady=True, previewPositionMs=1200)
        )
    else:
        if kind == "ios":
            storage = dict(state, exports=1, mono=1, square=1, brightness=0)
        else:
            storage = {
                "durationMs": 3750,
                "clips": 2,
                "filter": "Mono",
                "square": True,
                "speedPercent": 200,
                "brightness": 0,
            }
        report["touchrig"] = {"fresh": True, "seq": 8, "fields": sorted(storage)}
        files["touchrig.json"] = data({"route": "editor", "storage": storage})
    return report, files


class MobileJobTests(Case):
    def setUp(self):
        super().setUp()
        self.owner = {"token": access.token()}
        access.init(self.owner["token"])
        queue.init()
        source = self.root / "project"
        source.mkdir()
        (source / "Settings.json").write_text("{}")
        self.at = workspace_store.initialize("app", source)["revision"]

    def test_stage_options_are_portable_and_cannot_select_a_device_or_a_command(self):
        default = jobs.validate(STAGE)
        self.assertEqual(
            (default["module"], default["ability"], default["installDeps"]), ("entry", "EntryAbility", False)
        )
        self.assertNotIn("debug", default)
        spec = dict(STAGE, module="editor", ability="MainAbility", installDeps=True, steps=STEPS, debug=True)
        normalized = jobs.validate(spec)
        self.assertEqual(jobs.validate(normalized), normalized)
        self.assertEqual({k: normalized[k] for k in spec}, spec)
        for change in (
            {"package": "dev.demo"},
            {"package": "dev.example.bad_"},
            {"module": "../entry"},
            {"ability": "EntryAbility -D"},
            {"subdir": "/tmp"},
            {"installDeps": 1},
            {"target": "any"},
            {"hdc": "/tmp/hdc"},
            {"allowUnsigned": True},
            {"imageRoot": "local"},
            {"window": True},
            {"test": True},
            {"touchrig": True},
            {"profile": "xcode"},
            {"offline": True},
            {"steps": STEPS[:1]},
            {"steps": [{"op": "debug", "args": {"action": "attach"}}]},
        ):
            with self.subTest(change=change):
                self.raises("INVALID_ARGUMENT", jobs.validate, {**spec, **change})

    def test_android_module_is_a_top_level_name_and_preserves_default_request_identity(self):
        base = {"kind": "android", "package": APP}
        key = queue.submit("app", self.at, base, "android")["jobId"]
        self.assertNotIn("module", queue.spec(key))
        self.assertEqual(queue.submit("app", self.at, dict(base, module="app"), "android")["jobId"], key)
        custom = dict(base, module="mobile-ui_2")
        self.raises("REQUEST_CONFLICT", queue.submit, "app", self.at, custom, "android")
        other = queue.submit("app", self.at, custom, "custom")["jobId"]
        self.assertEqual(queue.spec(other)["module"], "mobile-ui_2")
        for module in ("", None, 1, ":mobile", "mobile:task", "../app", "sub/app", "-foo", "m" * 65):
            with self.subTest(module=module):
                self.raises("INVALID_ARGUMENT", jobs.validate, dict(base, module=module))
        self.assertEqual(jobs.validate(dict(suite("android"), module="app")), jobs.validate(suite("android")))
        self.raises("INVALID_ARGUMENT", jobs.validate, dict(suite("android"), module="mobile"))

    def test_extra_color_observations_must_agree_even_for_square_exports(self):
        for kind in PLATFORMS:
            _, files = receipt(kind)
            observed = parse_json(files["state.json"] if kind == "harmony" else files["touchrig.json"])
            state = observed if kind == "harmony" else observed["storage"]
            legacy = jobs.check_state(kind, state)
            state.update(contrast=0, saturation=0, filter="Mono", cropRatioMilli=1000)
            self.assertEqual(jobs.check_state(kind, state), legacy)
            for changed in ({"filter": "Fade"}, {"contrast": False}, {"saturation": 20}, {"cropRatioMilli": 800}):
                self.raises("INVALID_ARGUMENT", jobs.check_state, kind, {**state, **changed})

    def test_color_suite_requires_actual_amber_levels_and_color_media(self):
        for kind in PLATFORMS:
            name = jobs.AMBER_SUITES["1:1"]
            spec = jobs.validate(dict(suite(kind), suite=name))
            report, files = receipt(kind)
            key = "state.json" if kind == "harmony" else "touchrig.json"
            original = parse_json(files[key])
            state = original if kind == "harmony" else original["storage"]
            if kind != "android":
                state["mono"] = 0 if kind == "ios" else False
            state.update(filter="Amber", brightness=10, contrast=-10, saturation=20, cropRatioMilli=1000)
            if kind != "harmony":
                report["touchrig"]["fields"] = sorted(state)
            files[key] = data(original)
            accepted = report["acceptance"]
            accepted.update(suite=name, state=jobs.check_state(kind, state, name))
            self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, report, files)
            accepted["checks"]["color"] = accepted["checks"].pop("monochrome")
            jobs.validate_result(spec, report, files)
            for field in ("filter", "brightness", "contrast", "saturation", "cropRatioMilli"):
                with patch.dict(state, {field: 0}):
                    self.raises("INVALID_ARGUMENT", jobs.check_state, kind, state, name)
                with patch.dict(state):
                    del state[field]
                    self.raises("INVALID_ARGUMENT", jobs.check_state, kind, state, name)

    def test_canvas_preset_is_bound_to_observation_and_exact_output_dimensions(self):
        for kind in PLATFORMS:
            for ratio, width, height, milli in (
                ("4:3", 960, 720, 1333),
                ("4:5", 576, 720, 800),
                ("9:16", 720, 1280, 563),
                ("16:9", 1280, 720, 1778),
            ):
                with self.subTest(kind=kind, ratio=ratio):
                    name = jobs.CROP_SUITES[ratio]
                    spec = jobs.validate(dict(suite(kind), suite=name))
                    report, files = receipt(kind)
                    accepted = report["acceptance"]
                    accepted["suite"] = name
                    accepted["state"].update(square=False, cropRatioMilli=milli)
                    accepted["media"].update(width=width, height=height)
                    key = "state.json" if kind == "harmony" else "touchrig.json"
                    original = parse_json(files[key])
                    storage = original if kind == "harmony" else original["storage"]
                    storage.update(square=0 if kind == "ios" else False, cropRatioMilli=milli)
                    if kind != "harmony":
                        report["touchrig"]["fields"] = sorted(storage)
                    files[key] = data(original)
                    jobs.validate_result(spec, report, files)
                    self.raises(
                        "INVALID_ARGUMENT", jobs.validate_result, jobs.validate(suite(kind)), report, files
                    )
                    for invalid in (width + 1, width / 2, float(width)):
                        accepted["media"]["width"] = invalid
                        self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, report, files)
                    accepted["media"]["width"] = width
                    accepted["media"]["height"] = height - 1
                    self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, report, files)
                    accepted["media"]["height"] = height
                    for invalid in (1000, 562, None, True, float(milli)):
                        storage["cropRatioMilli"] = invalid
                        files[key] = data(original)
                        self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, report, files)

    def test_only_native_jobs_can_request_a_fixed_probe_and_suite(self):
        for kind in PLATFORMS:
            spec = suite(kind)
            self.assertTrue(jobs.validate(spec)["debug"])
            changes = [
                {"suite": "custom"},
                {"suite": ["cutleaf-v1"]},
                {"steps": STEPS},
                {"subdir": "other"},
                {"package": "dev.other.app"},
                {"debug": 1},
                {"debug": "true"},
                {"debug": {"command": "continue"}},
            ]
            if kind == "harmony":
                changes.extend([{"module": "custom"}, {"ability": "MainAbility"}])
            else:
                changes.extend([{"touchrig": False}, {"module": "entry"}, {"installDeps": False}])
            for change in changes:
                with self.subTest(kind=kind, change=change):
                    self.raises("INVALID_ARGUMENT", jobs.validate, {**spec, **change})
        for spec in ({"kind": "inspect"}, {"kind": "exec", "argv": ["true"]}, {"kind": "cutleaf"}):
            for change in ({"debug": True}, {"suite": "cutleaf-v1"}):
                self.raises("INVALID_ARGUMENT", jobs.validate, {**spec, **change})

    def test_pre_upgrade_mobile_requests_keep_the_same_canonical_form_and_replay_identity(self):
        for kind, package, profile in (("ios", None, "xcode"), ("android", APP, None)):
            old = {
                "kind": kind,
                "profile": profile,
                "subdir": kind,
                "package": package,
                "offline": False,
                "test": False,
                "touchrig": True,
                "steps": STEPS,
            }
            key = queue.submit("app", self.at, old, kind)["jobId"]
            self.assertEqual(queue.spec(key), old)
            self.assertEqual(queue.submit("app", self.at, dict(old, debug=False), kind)["jobId"], key)
            self.raises("REQUEST_CONFLICT", queue.submit, "app", self.at, dict(old, debug=True), kind)
            self.assertEqual(len(queue.events(key)["events"]), 1)

    def test_mobile_worker_must_pin_branch_revision_kind_and_single_job_when_requested(self):
        branch = workspace_store.Workspace("app")
        branch.fork("other", self.at)
        for kind in PLATFORMS:
            self.raises("INVALID_ARGUMENT", access.worker, "host", [kind])
            self.raises("INVALID_ARGUMENT", access.worker, "host", [kind], name="app")
        sibling = queue.submit("app", self.at, STAGE, "sibling")["jobId"]
        key = queue.submit("app", self.at, STAGE, "specific")["jobId"]
        later = branch.commit(self.at, {"guide": "new"})["revision"]
        for name, at, kind in (("other", self.at, "harmony"), ("app", later, "harmony"), ("app", self.at, "ios")):
            self.raises("INVALID_ARGUMENT", access.worker, "host", [kind], name=name, at=at, job_id=key)
        worker = access.worker("host", ["harmony"], name="app", at=self.at, job_id=key)
        self.raises("ACCESS_DENIED", call, worker, "worker.claim", jobId=sibling)
        job = call(worker, "worker.claim")["job"]
        self.assertEqual(job["jobId"], key)
        self.assertFalse(job["current"])
        scope = {"jobId": key, "lease": job["lease"]}
        self.assertEqual(call(worker, "worker.manifest", **scope)["revision"], self.at)
        other = access.worker("host", ["harmony"], name="app", at=self.at, job_id=sibling)
        self.raises("ACCESS_DENIED", call, other, "worker.manifest", **scope)
        with patch.object(sys, "platform", "darwin"), patch.dict(os.environ, SIMHARBOR_INSPECT_ONLY="0"):
            cloud_runners.authorize(worker, job)
            self.raises("AUTH_FAILED", cloud_runners.authorize, other, job)
            self.raises("AUTH_FAILED", cloud_runners.authorize, worker, dict(job, spec={"kind": "ios"}))
        with patch.dict(os.environ, SIMHARBOR_INSPECT_ONLY="1"):
            self.raises("AUTH_FAILED", cloud_runners.authorize, worker, job)
        queue.cancel(key)
        self.raises("LEASE_LOST", call, worker, "worker.manifest", **scope)
        self.assertIsNone(call(worker, "worker.claim")["job"])

    def test_harmony_queue_requires_matching_build_flow_and_confirmed_debugger_cleanup(self):
        spec = dict(STAGE, steps=STEPS, debug=True)
        key = queue.submit("app", self.at, spec, "debug")["jobId"]
        lease = queue.claim("mac", ["harmony"], job_id=key)["job"]["lease"]
        args = ("mac", key, lease)
        proof = pause("harmony")
        report = {
            "phase": "completed",
            "launched": True,
            "released": True,
            "builder": "hvigor",
            "hapSha256": "a" * 64,
            "bundle": STAGE["package"],
            "flow": {"steps": 2, "assertions": 1},
            "debug": jobs.debug_summary(proof),
        }
        files = {"screen.png": PNG, "debug.json": data(proof)}
        for change in (
            {"phase": "verified"},
            {"bundle": APP},
            {"hapSha256": "bad"},
            {"builder": "gradle"},
            {"released": False},
            {"flow": {"steps": 2, "assertions": 0}},
            {"debug": None},
        ):
            with self.subTest(change=change):
                self.raises("INVALID_ARGUMENT", queue.finish, *args, {**report, **change}, files)
        for change in (
            {"state": "running"},
            {"backend": "jdi-jdwp"},
            {"threads": False},
            {"variables": ["private"]},
            {"resumed": False},
            {"detached": False},
            {"forwardRemoved": False},
            {"raw": "private"},
            {"frames": [{"name": "main", "file": "/private/Entry.ts"}]},
            {"frames": [{"name": "main", "line": 7}]},
        ):
            with self.subTest(change=change):
                invalid = {**files, "debug.json": data({**proof, **change})}
                self.raises("INVALID_ARGUMENT", queue.finish, *args, report, invalid)
        self.assertEqual(queue.outcome(key)["artifacts"], {})
        self.assertEqual(queue.finish(*args, report, files)["phase"], "completed")
        self.assertEqual(queue.artifact(key, "debug.json"), files["debug.json"])

    def test_summary_requires_real_counts_and_boolean_confirmations(self):
        spec = jobs.validate(suite("ios"))
        report, files = receipt("ios")
        for change in ({"frames": True}, {"resumed": 1}, {"detached": 1}, {"frames": 2}):
            with self.subTest(change=change):
                invalid = dict(report, debug={**report["debug"], **change})
                self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, invalid, files)

    def test_successful_launch_cannot_claim_unrequested_debug_or_acceptance(self):
        plain = jobs.validate({"kind": "ios"})
        report = {"phase": "completed", "launched": True, "released": True}
        files = {"screen.png": PNG}
        jobs.validate_result(plain, report, files)
        full, artifacts = receipt("ios")
        for field in ("acceptance", "debug"):
            with self.subTest(field=field):
                self.raises(
                    "INVALID_ARGUMENT", jobs.validate_result, plain, {**report, field: full[field]}, files
                )
        self.raises(
            "INVALID_ARGUMENT",
            jobs.validate_result,
            plain,
            report,
            {**files, "debug.json": artifacts["debug.json"]},
        )

    def test_cutleaf_requires_every_artifact_and_consistent_media_and_state(self):
        for kind in PLATFORMS:
            spec = jobs.validate(suite(kind))
            report, files = receipt(kind)
            jobs.validate_result(spec, report, files)
            for missing in files:
                with self.subTest(kind=kind, missing=missing):
                    partial = {k: v for k, v in files.items() if k != missing}
                    self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, report, partial)
            accepted = report["acceptance"]
            for change in (
                {"speedMs": 4000},
                {"sha256": "0" * 64},
                {"media": dict(accepted["media"], audioDuration=3.5)},
                {"checks": dict(accepted["checks"], audible=False)},
                {"state": dict(accepted["state"], mono=1)},
            ):
                with self.subTest(kind=kind, change=change):
                    invalid = dict(report, acceptance={**accepted, **change})
                    self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, invalid, files)
            if kind == "harmony":
                observed = parse_json(files["state.json"])
                for change in ({"exports": True}, {"previewReady": False}, {"previewPositionMs": 0}):
                    with self.subTest(kind=kind, change=change):
                        invalid = {**files, "state.json": data({**observed, **change})}
                        self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, report, invalid)
            else:
                for change in ({"speedPercent": 175}, {"square": False}, {"brightness": 10}):
                    with self.subTest(kind=kind, change=change):
                        observed = parse_json(files["touchrig.json"])
                        observed["storage"].update(change)
                        invalid = {**files, "touchrig.json": data(observed)}
                        self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, report, invalid)

    def test_failed_mobile_job_can_report_a_step_but_never_publish_unverified_outputs(self):
        for kind in PLATFORMS:
            key = queue.submit("app", self.at, suite(kind), kind)["jobId"]
            job = queue.claim("mac", [kind], job_id=key)["job"]
            lease = ("mac", key, job["lease"])
            failure = {"phase": "failed", "error": "ASSERTION_FAILED", "failedStep": 4}
            full, files = receipt(kind)
            for path in files:
                with self.subTest(kind=kind, path=path):
                    self.raises("INVALID_ARGUMENT", queue.finish, *lease, failure, {path: b"private"})
            for field in ("debug", "acceptance"):
                self.raises("INVALID_ARGUMENT", queue.finish, *lease, {**failure, field: full[field]}, {})
            self.assertEqual(queue.finish(*lease, failure, {})["phase"], "failed")
            reviewer = access.agent("app", "review", ["Settings.json"], [], evidence=[key])
            result = call(reviewer, "job.result", jobId=key)
            self.assertEqual(result["artifacts"], {})
            self.assertEqual(result["report"], failure)
            self.raises("ACCESS_DENIED", call, reviewer, "job.artifact", jobId=key, path="screen.png")

    def test_agent_can_only_receive_permitted_compiler_locations(self):
        project = workspace_store.Workspace("app")
        at = project.commit(self.at, {"App.swift": "test", "Other.swift": "other"})["revision"]
        spec = jobs.validate({"kind": "ios"})
        key = queue.submit("app", at, spec, "fault")["jobId"]
        job = queue.claim("mac", ["ios"], job_id=key)["job"]
        report = {
            "phase": "failed",
            "stage": "build",
            "error": "BUILD_FAILED",
            "locations": [{"path": "App.swift", "line": 10}, {"path": "Other.swift", "line": 13}],
        }
        for change in (
            {"path": "/unknown/App.swift"},
            {"path": "../App.swift"},
            {"line": True},
            {"detail": "private"},
        ):
            with patch.dict(report["locations"][0], change):
                self.raises("INVALID_ARGUMENT", jobs.validate_result, spec, report, {})
        queue.finish("mac", key, job["lease"], report, {})
        agent = access.agent("app", "fix", ["App.swift"], [], evidence=[key])
        result = call(agent, "job.result", jobId=key)
        self.assertEqual(result["report"]["locations"], [report["locations"][0]])
        self.assertEqual(result["report"]["stage"], "build")
        self.assertNotIn("Other.swift", str(result))
        other = access.agent("app", "empty", ["Settings.json"], [], evidence=[key])
        self.assertNotIn("locations", call(other, "job.result", jobId=key)["report"])

    def test_agent_feedback_excludes_debug_media_private_state_and_worker_details(self):
        agent = access.agent("app", "editor", ["Settings.json"], [], check=True)
        for kind in PLATFORMS:
            spec = suite(kind)
            self.raises(
                "ACCESS_DENIED", call, agent, "job.submit", name="app", at=self.at, spec=spec, requestId=kind
            )
            key = queue.submit("app", self.at, spec, kind)["jobId"]
            job = queue.claim("mac", [kind], job_id=key)["job"]
            report, files = receipt(kind)
            report["log"] = "private details"
            queue.finish("mac", key, job["lease"], report, files)
            self.raises("ACCESS_DENIED", call, agent, "job.result", jobId=key)
            reviewer = access.agent("app", "review", ["Settings.json"], [], evidence=[key])
            result = call(reviewer, "job.result", jobId=key)
            visible = {"screen.png"} if kind == "harmony" else {"screen.png", "touchrig.json"}
            self.assertEqual(set(result["artifacts"]), visible)
            self.assertEqual(result["report"], {"phase": "verified", "flow": report["flow"]})
            for path, contents in files.items():
                args = {"jobId": key, "path": path}
                self.assertEqual(call(self.owner, "job.artifact", **args), contents)
                if path in visible:
                    self.assertEqual(call(reviewer, "job.artifact", **args), contents)
                else:
                    self.raises("ACCESS_DENIED", call, reviewer, "job.artifact", **args)
