"""Regression cases collected while building Cutleaf through the host."""

import hashlib
import os
import runpy
import struct
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from examples.Cutleaf.tools import acceptance, android_edits, ios_edits
from simharbor import agent, assignment, common, delivery, host, interactions, scaffold
from simharbor.common import mkdir, new_directory, parse_json
from simharbor.contract import OPS, validate
from simharbor.errors import Failure
from simharbor.flows import validate_steps
from simharbor.session import FULL, Session
from simharbor.touchrig.debugger import _project_variables, _variable
from simharbor.workspace import fingerprint
from tests.base import Case, task


class AndroidReimportTests(Case):
    def test_choose_exact_injected_movie_then_assert_both_presentation_times(self):
        name = "Harbor-012345abcdef.mp4"
        steps = android_edits.reedit(name)
        validate_steps(steps, acceptance=True)
        selections = [s["args"] for s in steps if s["op"] == "ui.tap" and "label" in s["args"]]
        self.assertEqual(selections, [{"label": name}])
        waits = [s["args"] for s in steps if s["op"] == "ui.wait"]
        self.assertEqual([w.get("label") for w in waits], [name, "00:03.75", f"Clip 1, {name}", "00:07.50", None])
        self.assertEqual(waits[2]["target"], "clip_0")
        self.assertEqual(waits[-1]["target"], "export_done")

    def test_verify_injected_names_after_import_redo_and_append(self):
        original, edited = "Harbor-012345abcdef.mp4", "Harbor-abcdef012345.mp4"
        steps = android_edits.append_and_cancel(original, edited)
        validate_steps(steps, acceptance=True)
        waits = [s["args"] for s in steps if s["op"] == "ui.wait"]
        self.assertEqual(
            [(w["target"], w["label"]) for w in waits if w["target"] in ("player_total", "clip_0", "clip_1")],
            [
                ("player_total", "00:08.00"),
                ("clip_0", f"Clip 1, {original}"),
                ("player_total", "00:03.75"),
                ("player_total", "00:08.00"),
                ("clip_0", f"Clip 1, {original}"),
                ("player_total", "00:11.75"),
                ("clip_0", f"Clip 1, {original}"),
                ("clip_1", f"Clip 2, {edited}"),
            ],
        )

    def test_same_duration_with_an_old_copy_in_the_second_slot_fails(self):
        steps = android_edits.append_and_cancel("Harbor-012345abcdef.mp4", "Harbor-abcdef012345.mp4")
        check = next(s for s in steps if s["args"].get("target") == "clip_1")
        stale = {
            "nodes": [
                {"id": "player_total", "label": "00:11.75"},
                {"id": "clip_0", "label": "Clip 1, Harbor-012345abcdef.mp4"},
                {"id": "clip_1", "label": "Clip 2, Harbor-000000000000.mp4"},
            ]
        }
        device = Mock()
        with patch.object(android_edits.android, "tree", return_value=stale):
            self.raises(
                "ASSERTION_FAILED",
                android_edits.android.interact,
                device,
                check["op"],
                {**check["args"], "timeoutMs": 0},
            )
        device.command.assert_not_called()

    @staticmethod
    def empty_picker():
        return {
            "package": "com.android.documentsui",
            "truncated": False,
            "nodes": [
                {"id": "header_title", "label": "Recent files"},
                {"id": "message", "label": "No items"},
            ],
        }

    def test_single_reopen_after_two_empty_reads_without_selecting_any_file(self):
        picker = self.empty_picker()
        loading = {**picker, "nodes": picker["nodes"][:1]}
        device = Mock()
        with (
            patch("time.sleep"),
            patch.object(android_edits.android, "tree", side_effect=[loading, picker, picker]),
            patch.object(android_edits.android, "interact") as interact,
            patch.object(
                android_edits.android,
                "foreground",
                side_effect=[acceptance.BUNDLE, picker["package"], acceptance.BUNDLE],
            ),
        ):
            self.assertTrue(android_edits.open_import(device))
        device.command.assert_called_once_with("shell", "input", "keyevent", "KEYCODE_BACK")
        self.assertEqual([c.args[1] for c in interact.call_args_list], ["ui.tap", "ui.wait", "ui.tap"])
        self.assertEqual([c.args[2]["target"] for c in interact.call_args_list], ["media_import"] * 3)

    def test_title_only_resets_empty_count_and_does_not_hide_a_loaded_file(self):
        picker = self.empty_picker()
        loading = {**picker, "nodes": picker["nodes"][:1]}
        loaded = {**picker, "nodes": [*loading["nodes"], {"id": "android:id/title", "label": "movie.mp4"}]}
        device = Mock()
        with (
            patch("time.sleep"),
            patch.object(android_edits.android, "tree", side_effect=[picker, loading, picker, loaded]) as tree,
            patch.object(android_edits.android, "interact") as interact,
            patch.object(android_edits.android, "foreground", return_value=acceptance.BUNDLE),
        ):
            self.assertFalse(android_edits.open_import(device))
        self.assertEqual(tree.call_count, 4)
        device.command.assert_not_called()
        interact.assert_called_once_with(device, "ui.tap", {"target": "media_import"})

    def test_never_back_out_of_a_changed_or_partially_loaded_picker(self):
        picker = self.empty_picker()
        for other in (
            {**picker, "truncated": True},
            {**picker, "nodes": [{"id": "header_title", "label": "Downloads"}]},
            {**picker, "nodes": picker["nodes"] + [{"id": "android:id/title", "label": "unrelated.mp4"}]},
            {**picker, "nodes": [picker["nodes"][0], {"id": "message", "label": "Access denied"}]},
        ):
            device = Mock()
            with (
                patch("time.sleep"),
                patch.object(android_edits.android, "tree", side_effect=[picker, other]),
                patch.object(android_edits.android, "interact") as interact,
                patch.object(android_edits.android, "foreground", return_value=acceptance.BUNDLE),
            ):
                self.assertFalse(android_edits.open_import(device))
            device.command.assert_not_called()
            interact.assert_called_once_with(device, "ui.tap", {"target": "media_import"})

    def test_foreground_must_still_be_the_video_picker_before_back(self):
        picker = self.empty_picker()
        device = Mock()
        with (
            patch("time.sleep"),
            patch.object(android_edits.android, "tree", side_effect=[picker, picker]),
            patch.object(android_edits.android, "interact"),
            patch.object(android_edits.android, "foreground", return_value=acceptance.BUNDLE),
        ):
            self.raises("INVALID_ARGUMENT", android_edits.open_import, device)
        device.command.assert_not_called()

    def test_reject_missing_or_unchanged_reexport_even_if_ui_says_done(self):
        device = Mock()
        device.command.side_effect = ["", "304:450:110", "305:450:115"]
        for _ in range(2):
            self.raises("STALE_MOVIE", acceptance.require_android_export, device, "304:450:110")
        acceptance.require_android_export(device, "304:450:110")


class PhotosPickerTests(Case):
    def setUp(self):
        super().setUp()
        self.choose = ios_edits.saved_tile
        self.picker = ios_edits.picker
        self.timecode = ios_edits.timecode
        self.original = {
            "role": "Image",
            "label": "视频，十二秒",
            "id": ios_edits.TILE,
            "frame": [30, 450, 100, 100],
        }
        self.new = {**self.original, "label": "视频，二十四秒", "frame": [50, 230, 120, 100]}
        self.grid = {"screen": [10, 80, 400, 800], "nodes": [self.original, self.new], "truncated": False}

    def test_select_new_movie_from_geometry_and_prior_label(self):
        for order in ([self.original, self.new], [self.new, self.original]):
            self.grid["nodes"] = order
            self.assertEqual(self.choose(self.grid, self.original["label"]), {"x": 0.25, "y": 0.25})

    def test_wait_for_indexing_and_use_last_stable_position(self):
        source_only = {**self.grid, "nodes": [self.original]}
        old_frame = {**self.grid, "nodes": [self.original, {**self.new, "frame": [50, 250, 120, 100]}]}
        box = Mock()
        box.call.side_effect = [
            source_only,
            source_only,
            old_frame,
            {**self.grid, "truncated": True},
            self.grid,
            self.grid,
        ]
        with patch("time.sleep"):
            self.assertEqual(self.picker(box, self.original["label"]), self.grid)
        self.assertEqual(box.call.call_count, 6)

    def test_timeline_uses_measured_track_time(self):
        self.assertEqual(self.timecode(11.733333), "00:11.73")
        self.assertEqual(self.timecode(11.733333 * 2), "00:23.47")
        self.assertEqual(self.timecode(11.75 * 2), "00:23.50")

    def test_photos_displays_the_movie_edit_even_when_its_last_sample_ends_earlier(self):
        # The real 353-frame Android splice was slowed to a 706-tick edit by
        # AVFoundation. Its MP4 has 705 video samples and one 14,120/600 s edit.
        expected = 2 * 353 / 30
        media = {"audio": None, "videoStart": 0, "duration": 23.5, "containerDuration": 23.533333}
        timeline = ios_edits.photo_timeline(media, expected, 14120 / 600)
        self.assertEqual(self.timecode(timeline), "00:23.53")
        self.assertEqual(int(timeline * 1000 + 0.5), 23533)
        self.assertEqual(self.timecode(media["duration"]), "00:23.50")
        same = {**media, "containerDuration": 23.5}
        self.assertEqual(ios_edits.photo_timeline(same, 23.5, 23.5), 23.5)
        self.assertEqual(ios_edits.photo_timeline(same, expected, 14120 / 600), timeline)
        self.raises("MEDIA_MISMATCH", ios_edits.photo_timeline, same, expected, 23.5)
        for mutation in (
            {"duration": 23.466667},
            {"duration": 23.566667},
            {"containerDuration": 23.51},
            {"duration": 23.6, "containerDuration": 23.6},
            {"audio": "aac"},
            {"videoStart": 1 / 30},
        ):
            with self.subTest(mutation=mutation):
                self.raises("MEDIA_MISMATCH", ios_edits.photo_timeline, {**media, **mutation}, expected, timeline)

    def test_movie_clock_reads_both_header_versions_and_rejects_conflicting_edits(self):
        def atom(name, data):
            return struct.pack(">I4s", len(data) + 8, name) + data

        def video(version=0, *, scale=600, track=14120, edit=14120, start=20, count=1, rate=65536):
            header = struct.pack(">I", version << 24)
            times = header + bytes(16 if version else 8)
            mvhd = atom(b"mvhd", times + struct.pack(">IQ" if version else ">II", scale, 14120))
            tkhd = atom(b"tkhd", times + bytes(8) + struct.pack(">Q" if version else ">I", track))
            if edit is not None:
                data = struct.pack(">IQqI" if version else ">IIiI", count, edit, start, rate)
                tkhd += atom(b"edts", atom(b"elst", header + data))
            return atom(b"moov", mvhd + atom(b"trak", tkhd))

        file = self.root / "edited.mp4"
        for valid in (
            video(),
            video(1),
            video(edit=None),
            struct.pack(">I4sQ", 1, b"mdat", 20) + b"moov" + video(),
            video() + struct.pack(">I4s", 0, b"mdat"),
        ):
            file.write_bytes(valid)
            self.assertEqual(ios_edits.presentation(file), 14120 / 600)
        for invalid in (
            video(2),
            video(track=14100),
            video(edit=14100),
            video(count=2),
            video(start=-1),
            video(rate=0),
            video(scale=0),
            video() + video(),
            atom(b"moof", b"") + video(),
            video()[:-1],
            atom(b"moov", struct.pack(">I4s", 32, b"mvhd")) + video(),
            atom(b"moov", atom(b"mvhd", b"") + atom(b"trak", atom(b"tkhd", b""))),
            atom(b"free", b"") * 129 + video(),
            struct.pack(">I4sQ", 1, b"free", 2) + video(),
        ):
            file.write_bytes(invalid)
            self.raises("INVALID_MEDIA", ios_edits.presentation, file)

    def test_refuse_ambiguous_or_incomplete_picker(self):
        for nodes in (
            [self.original],
            [self.new, self.new],
            [self.original, self.original],
            [self.original, self.new, self.new],
            [self.new, {**self.original, "label": ""}],
        ):
            self.raises("PICKER_AMBIGUOUS", self.choose, {**self.grid, "nodes": nodes}, self.original["label"])
        self.raises("PICKER_AMBIGUOUS", self.choose, {**self.grid, "truncated": True}, self.original["label"])
        self.new["frame"] = [55, -60, 50, 40]
        self.raises("INVALID_ARGUMENT", self.choose, self.grid, self.original["label"])


class ProjectTests(Case):
    def test_seed_and_xcode_run_identical_editor_tests(self):
        sample = Path(__file__).resolve().parents[1] / "examples/Cutleaf"
        target = "Tests/CutleafUITests.swift"
        self.assertEqual((sample / target).read_bytes(), (sample / "ios" / target).read_bytes())
        project = sample / "ios/Cutleaf.xcodeproj/project.pbxproj"
        self.assertIn(f"path = {target};", project.read_text())

    def test_publish_never_replaces_a_target_created_during_staging(self):
        for kind in ("directory", "file", "dangling", "link"):
            with self.subTest(kind=kind):
                target = self.root / kind
                with self.assertRaises(Failure) as raised:
                    with new_directory(target) as staging:
                        (staging / "private").write_text("new")
                        self.assertFalse(target.exists())
                        if kind == "directory":
                            target.mkdir()
                        elif kind == "file":
                            target.write_text("keep")
                        else:
                            target.symlink_to(self.work if kind == "link" else self.root / "missing")
                        inode = target.lstat().st_ino
                self.assertEqual(raised.exception.code, "ALREADY_EXISTS")
                self.assertEqual(target.lstat().st_ino, inode)
                self.assertFalse(staging.exists())
                self.assertFalse((self.work / "private").exists())
                self.raises("ALREADY_EXISTS", scaffold.new, target)

    def test_failed_project_check_leaves_destination_available(self):
        target = self.root / "Example"
        with (
            patch("simharbor.scaffold.configure", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            scaffold.new(target)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.root.glob(".stage-*")), [])
        self.assertEqual(scaffold.new(target)["scheme"], "Example")

    def test_staging_does_not_mask_invalid_project_destination(self):
        target = self.root / "WouldContainSandbox"
        with patch.dict(os.environ, SIMHARBOR_HOME=str(target / "local")):
            self.raises("INVALID_ARGUMENT", scaffold.new, target)
        self.assertFalse(target.exists())

    def test_seed_is_published_only_with_complete_fixtures(self):
        target = self.root / "Seed"
        example = host.ROOT / "examples/Cutleaf"
        with patch.object(sys, "path", sys.path.copy()):
            seed = runpy.run_path(str(example / "tools/seed-ios"))["seed"]
        copy = scaffold.shutil.copyfile

        def interrupt(source, destination):
            if source == example / "Tests/CutleafUITests.swift":
                self.assertFalse(target.exists())
                raise KeyboardInterrupt
            return copy(source, destination)

        with patch("shutil.copyfile", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            seed(target)
        self.assertFalse(target.exists())
        with patch("builtins.print"):
            seed(target)
        self.assertFalse((target / "Tasks/smoke.json").exists())
        self.assertEqual(
            (target / "Tasks/edit.json").read_bytes(), (example / "Tests/ios-task.json").read_bytes()
        )
        self.assertEqual(
            (target / "Tests/CutleafUITests.swift").read_bytes(),
            (example / "Tests/CutleafUITests.swift").read_bytes(),
        )
        # The task must be solvable without an out-of-scope edit, even when
        # the reference app gains dependencies such as simulator probes.
        task = parse_json((target / "Tasks/edit.json").read_bytes())
        finished = example / "ios"
        self.assertEqual(task["editable"], ["Sources/App.swift"])
        self.assertEqual(len(task["creatable"]), 4)
        source = target / "Sources"
        for name in task["creatable"]:
            self.assertFalse((target / name).exists())
        for name in task["editable"] + task["creatable"]:
            copy(finished / name, target / name)
        self.assertEqual(
            {f.name: f.read_bytes() for f in source.glob("*.swift")},
            {f.name: f.read_bytes() for f in (finished / "Sources").glob("*.swift")},
        )

    def test_interrupted_delivery_can_retry_and_respects_late_destination(self):
        assignment.assign(self.state, task())
        session = Session("alpha")
        current = assignment.read_task(self.state)
        current.update(phase="verified", attempts=[{"source": fingerprint(self.work)}])
        assignment.persist(self.state, current)
        target = self.root / "Delivery"
        publish = common._rename_exclusive

        def compete(staged, destination):
            self.assertEqual(fingerprint(staged), fingerprint(self.work))
            destination.mkdir()
            (destination / "owner").write_text("keep")
            publish(staged, destination)

        with patch("simharbor.common._rename_exclusive", side_effect=compete):
            self.raises("ALREADY_EXISTS", delivery.deliver, session, target)
        self.assertEqual([p.name for p in target.iterdir()], ["owner"])
        target = self.root / "Retry"
        with (
            patch("simharbor.delivery.shutil.copyfile", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            delivery.deliver(session, target)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.root.glob(".stage-*")), [])
        delivery.deliver(session, target)
        self.assertEqual(fingerprint(target), fingerprint(self.work))

    def test_resource_shell_has_both_recipes(self):
        movie = self.root / "fixture.mp4"
        movie.write_bytes(b"fixture")
        dest = self.root / "SwiftStart"
        result = scaffold.new(dest, template="blank", title="Start here", resources=[movie])
        self.assertEqual(Path(result["project"]), dest)
        self.assertIn("PBXResourcesBuildPhase", (dest / "SwiftStart.xcodeproj/project.pbxproj").read_text())
        self.assertIn('glob(["Resources/*"])', (dest / "BUILD.bazel").read_text())
        self.assertEqual((dest / "Resources" / movie.name).read_bytes(), movie.read_bytes())
        self.assertIn("app.placeholder", (dest / "Sources/App.swift").read_text())
        self.assertNotIn("HarborStore", (dest / "Sources/App.swift").read_text())
        self.raises("ALREADY_EXISTS", scaffold.new, dest)
        self.raises("INVALID_ARGUMENT", scaffold.new, self.root / "More", resources=[movie, movie])
        self.raises(
            "INVALID_ARGUMENT", scaffold.new, self.root / "Wrong", resources=[self.work / "Sources/App.swift"]
        )

    def test_seed_matches_immutable_cases(self):
        example = host.ROOT / "examples/Cutleaf"
        spec = parse_json((example / "Tests/ios-task.json").read_bytes())
        assignment.validate_task(spec)
        self.assertEqual([case["name"] for case in spec["scenarios"]], ["timeline", "grade", "render"])

    def test_deliver_only_the_verdict_inputs(self):
        assignment.assign(self.state, task())
        session = Session("alpha")
        target = self.root / "Shipped"
        self.raises("NOT_VERIFIED", delivery.deliver, session, target)
        self.assertFalse(target.exists())
        current = assignment.read_task(self.state)
        current.update(phase="verified", attempts=[{"source": fingerprint(self.work)}])
        assignment.persist(self.state, current)
        (self.work / ".env.production").write_text("ignored")
        (mkdir(self.work / "build") / "X.bin").write_bytes(b"x")
        (self.work / "link").symlink_to(self.root / "elsewhere")
        report = delivery.deliver(session, target)
        self.assertEqual(fingerprint(target), report["source"])
        self.assertEqual(report["files"], 3)
        self.assertFalse((target / "link").is_symlink())
        self.assertFalse((target / ".env.production").exists())
        self.assertFalse((target / "build").exists())
        self.raises("ALREADY_EXISTS", delivery.deliver, session, target)
        self.raises("INVALID_ARGUMENT", delivery.deliver, session, self.work / "inside")
        self.raises("INVALID_ARGUMENT", delivery.deliver, session, self.root / "original/export")
        (self.work / "Sources/App.swift").write_text("unverified")
        self.raises("NOT_VERIFIED", delivery.deliver, session, self.root / "Stale")

    def test_pull_uses_a_single_regular_leaf_and_never_overwrites(self):
        folder = mkdir(self.root / "Data/Documents")
        movie = folder / "clip.mp4"
        output = self.root / "out.mp4"
        movie.write_bytes(b"video")
        self.assertEqual(
            delivery.copy_document(folder.parent, movie.name, output)["sha256"],
            hashlib.sha256(b"video").hexdigest(),
        )
        self.raises("ALREADY_EXISTS", delivery.copy_document, folder.parent, movie.name, output)
        for name in ("../clip.mp4", "/file", ".", "a/b.mp4", "file\0name"):
            self.raises("INVALID_ARGUMENT", delivery.copy_document, folder.parent, name, output)
        self.raises("INVALID_ARGUMENT", delivery.copy_document, folder.parent, movie.name, self.root / "large", 2)
        (folder / "alias.mp4").symlink_to(movie)
        self.raises("DOCUMENT_UNAVAILABLE", delivery.copy_document, folder.parent, "alias.mp4", output)
        os.link(movie, folder / "twin.mp4")
        self.raises("INVALID_ARGUMENT", delivery.copy_document, folder.parent, movie.name, output)
        outside = mkdir(self.root / "Fake")
        (outside / "Documents").symlink_to(folder)
        self.raises("DOCUMENT_UNAVAILABLE", delivery.copy_document, outside, movie.name, output)
        self.assertEqual(output.read_bytes(), b"video")

    def test_pull_local_app_only(self):
        with patch("simharbor.devices.verify", return_value="Shutdown"):
            self.raises("NOT_BOOTED", delivery.pull, Session("alpha"), "clip.mp4", self.root / "out.mp4")
        for key in ("pull", "deliver", "codex", "android.run", "movie.inspect"):
            self.assertNotIn(key, OPS)


class AgentImprovements(Case):
    def test_task_paths_match_the_spelling_in_the_fingerprint(self):
        mkdir(self.work / "Sources/build")
        for alias in ("Sources/BUILD/Clip.swift", "sources/Clip.swift"):
            self.raises("INVALID_ARGUMENT", assignment.safe_source, self.work, alias, True)
        self.raises("INVALID_ARGUMENT", assignment.safe_source, self.work, "Sources/app.swift")

    def test_authorized_paths_must_be_included_in_the_project_fingerprint(self):
        original = fingerprint(self.work)
        for directory in (
            "build",
            "bazel-out",
            "DerivedData",
            "xcuserdata",
            "node_modules",
            "Pods",
            "__pycache__",
        ):
            folder = mkdir(self.work / "Sources" / directory)
            (folder / "Clip.swift").write_text("let ignored = true")
            for key in ("editable", "readOnly", "creatable"):
                filename = "New.swift" if key == "creatable" else "Clip.swift"
                path = f"Sources/{directory}/{filename}"
                with self.subTest(path=path, key=key):
                    self.raises("INVALID_ARGUMENT", assignment.assign, self.state, task(**{key: [path]}))
        self.assertEqual(fingerprint(self.work), original)

    def test_empty_file_can_be_initialized_once_with_its_revision(self):
        path = "Sources/App.swift"
        (self.work / path).write_bytes(b"")
        assignment.assign(self.state, task())
        current = assignment.read_task(self.state)
        current["phase"] = "failed"
        page = assignment.read(self.state, current, path)
        args = {"path": path, "before": "", "after": "let clip = 0\n", "revision": page["revision"]}
        validate(args, OPS["agent.patch"].inputs)
        result = assignment.patch(self.state, current, **args)
        self.assertEqual((self.work / path).read_text(), args["after"])
        self.raises("STALE_SOURCE", assignment.patch, self.state, current, **args)
        args["revision"] = result["revision"]
        self.raises("INVALID_ARGUMENT", assignment.patch, self.state, current, **args)
        self.assertEqual((self.work / path).read_text(), args["after"])
        self.raises("INVALID_ARGUMENT", validate, {"path": path, "text": ""}, OPS["agent.create"].inputs)

    def test_interrupted_source_creation_has_no_partial_file(self):
        assignment.assign(self.state, task())
        current = assignment.read_task(self.state)
        current["phase"] = "failed"
        path = "Sources/New.swift"
        original = fingerprint(self.work)
        with (
            patch("simharbor.common._rename_exclusive", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            assignment.create(self.state, current, path, "let x = 3")
        self.assertFalse((self.work / path).exists())
        self.assertEqual(fingerprint(self.work), original)
        assignment.create(self.state, current, path, "let x = 3")
        self.raises("STALE_SOURCE", assignment.create, self.state, current, path, "let x = 4")
        self.assertEqual((self.work / path).read_text(), "let x = 3")

    def test_full_source_patch_and_read_across_long_lines(self):
        path = "Sources/App.swift"
        content = "α" * 48001 + "\r\n" + "let a=0\n" * 600
        (self.work / path).write_bytes(content.encode())
        assignment.assign(self.state, task())
        current = assignment.read_task(self.state)
        current["phase"] = "failed"
        first = assignment.read(self.state, current, path, lines=1500)
        cursor = first["next"]
        validate(cursor, OPS["agent.read"].inputs)
        second = assignment.read(self.state, current, **cursor)
        self.assertEqual(first["text"] + second["text"], content)
        self.assertIsNone(second["next"])
        args = {
            "path": path,
            "revision": first["revision"],
            "before": "α" * 38000 + "α\r\n",
            "after": "β" * 42000,
        }
        validate(args, OPS["agent.patch"].inputs)
        assignment.patch(self.state, current, **args)
        self.raises("STALE_SOURCE", assignment.read, self.state, current, **cursor)
        page = agent.invoke(self.state, "agent.diff", {}, FULL)
        pieces = [page["patch"]]
        while page["next"]:
            validate(page["next"], OPS["agent.diff"].inputs)
            page = agent.invoke(self.state, "agent.diff", page["next"], FULL)
            pieces.append(page["patch"])
        self.assertGreater(len(pieces), 2)
        self.assertEqual("".join(pieces), assignment.diff(self.state, current)["patch"])
        self.raises("STALE_SOURCE", agent.invoke, self.state, "agent.diff", {"revision": "stale"}, FULL)

    def test_gesture_observation_is_separate_from_success(self):
        fields = {"targets": ["time.duration"], "fields": ["storage.parts"]}
        args = {"target": "tool.split", "observe": fields}
        validate(args, OPS["ui.tap"].inputs)
        with (
            patch.object(interactions, "rpc", return_value={"ok": True}) as send,
            patch.object(
                interactions,
                "tree",
                return_value={
                    "nodes": [{"id": "time.duration", "label": "8"}, {"id": "omitted"}],
                    "truncated": False,
                },
            ),
            patch.object(interactions.runtime, "sdk", return_value={"storage": {"parts": 2}}),
        ):
            result = interactions.interaction(self.state, "ui.tap", args)
            send.assert_called_once_with(self.state, "ui", command={"action": "tap", "target": "tool.split"})
            self.assertEqual(result["observation"]["fields"]["storage.parts"], 2)
            self.assertEqual(result["observation"]["elements"], [{"id": "time.duration", "label": "8"}])
        with (
            patch.object(interactions, "rpc", return_value={"ok": True}) as send,
            patch.object(interactions, "tree", side_effect=Failure("BUSY", "Busy", 3)),
        ):
            result = interactions.interaction(self.state, "ui.tap", args)
            self.assertTrue(result["delivered"])
            self.assertEqual(result["observationError"]["code"], "BUSY")
            self.assertEqual(send.call_count, 1)
        with patch.object(interactions, "rpc") as send:
            self.raises(
                "INVALID_ARGUMENT", interactions.interaction, self.state, "ui.tap", {"target": "x", "observe": {}}
            )
            send.assert_not_called()

    def test_lldb_reads_only_swift_numeric_backing_fields(self):
        base = {"type": "Double", "name": "cut", "value": "Double @ 0x1234", "variablesReference": 4}
        query = Mock(return_value={"variables": [{"name": "_value", "value": "4.0"}]})
        result = _project_variables([base, {**base, "name": "token"}, {**base, "type": "String"}], query, 123.0)
        self.assertEqual([v["value"] for v in result], [4.0, "<redacted>", "<redacted>"])
        self.assertTrue(all(v["variablesReference"] == 0 for v in result))
        query.assert_called_once_with("variables", {"variablesReference": 4, "start": 0, "count": 1}, 123.0)
        for child in [
            {"name": "_value", "value": "nan"},
            {"name": "_value", "value": "4 secret"},
            {"name": "anything", "value": "1"},
        ]:
            query.return_value = {"variables": [child]}
            self.assertEqual(_project_variables([base], query, 0)[0]["value"], "<redacted>")
        self.assertEqual(_variable({**base, "value": "(_value = 4)"})["value"], 4)
        self.assertEqual(_variable({**base, "value": "(_value = 4)", "name": "email"})["value"], "<redacted>")
