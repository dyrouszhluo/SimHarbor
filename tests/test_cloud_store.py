import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from simharbor import cloud_store as cloud
from simharbor import workspace_store as store
from simharbor.errors import Failure
from tests.base import Case


def upload(body, mode=False):
    digest = hashlib.sha256(body).hexdigest()
    cloud.store_object(digest, body)
    return [digest, len(body), mode]


class CloudStoreTests(Case):
    def setUp(self):
        super().setUp()
        cloud.init()
        self.file = upload(b"a\r\nb\r\nc\r\n")
        self.files = {"main": self.file, "script": [*self.file[:2], True]}
        self.base = cloud.create("main", self.files)["revision"]
        self.main = store.Workspace("main")
        self.main.fork("work")
        self.work = store.Workspace("work")

    def test_inventory_immutable_replacement_and_dedup(self):
        cloud.init()
        self.assertEqual(cloud.stats(), {"workspaces": 2, "revisions": 1, "objects": 1, "bytes": 9})
        empty = hashlib.sha256(b"").hexdigest()
        inventory = {self.file[0]: 9, empty: 0}
        self.assertEqual(cloud.missing(inventory), {"missing": [empty]})
        self.raises("OBJECT_MISSING", cloud.create, "main", {"test": [empty, 0, False]}, self.base)
        self.raises("DIGEST_MISMATCH", cloud.store_object, empty, b"wrong")
        self.assertEqual(cloud.store_object(empty, b""), {"sha256": empty, "bytes": 0})
        cloud.store_object(empty, b"")
        self.assertEqual(cloud.missing(inventory), {"missing": []})
        self.assertEqual(cloud.stats()["objects"], 2)
        self.raises("ALREADY_EXISTS", cloud.create, "main", self.files)
        replacement = {"test": [empty, 0, False]}
        result = cloud.create("main", replacement, self.base, "replace")
        self.assertEqual(result["parent"], self.base)
        self.assertEqual(cloud.manifest("main")["files"], replacement)
        self.assertEqual(cloud.manifest("main", self.base)["files"], self.files)
        self.assertEqual(cloud.read_object("main", self.base, self.file[0]), b"a\r\nb\r\nc\r\n")
        self.raises("OBJECT_MISSING", cloud.read_object, "main", result["revision"], self.file[0])
        self.raises("STALE_WORKSPACE", cloud.create, "main", self.files, self.base)
        self.assertEqual(self.main.history()["history"][0]["note"], "replace")
        self.assertEqual(
            [(w["name"], w["bytes"]) for w in cloud.list_workspaces()["workspaces"]], [("main", 0), ("work", 18)]
        )

    def test_scoped_downloads_exclude_unrelated_revisions_and_run_artifacts(self):
        later = self.work.commit(self.base, {"extra": "new"})["revision"]
        digest = cloud.manifest("work")["files"]["extra"][0]
        self.raises("OBJECT_MISSING", cloud.read_object, "main", self.base, digest)
        self.raises("REVISION_MISSING", cloud.read_object, "main", later, digest)
        self.raises("REVISION_MISSING", cloud.manifest, "main", later)
        self.raises("INVALID_ARGUMENT", cloud.read_object, "work", None, digest)
        job, _ = self.main.begin("inspect")
        run = self.main.finish(job, {"phase": "completed"}, {"evidence": b"private"})
        self.raises(
            "OBJECT_MISSING", cloud.read_object, "main", self.base, run["artifacts"]["evidence"]["sha256"]
        )
        merged = cloud.merge("main", "work", self.base, later)["revision"]
        self.assertEqual(cloud.read_object("main", merged, digest), b"new")
        self.raises("REVISION_MISSING", cloud.read_object, "main", later, digest)

    def test_tampered_objects_cannot_be_reused(self):
        digest = self.file[0]
        with store.connect(write=True) as db:
            db.execute("UPDATE objects SET body=?", (b"corrupted",))
        self.raises("CORRUPT_OBJECT", cloud.missing, {digest: 9})
        self.raises("CORRUPT_OBJECT", cloud.read_object, "main", self.base, digest)
        self.raises("CORRUPT_OBJECT", cloud.create, "other", self.files)
        self.raises("CORRUPT_OBJECT", cloud.store_object, digest, b"a\r\nb\r\nc\r\n")
        self.raises("WORKSPACE_MISSING", cloud.manifest, "other")

    def test_untrusted_records_and_path_collisions(self):
        digest = self.file[0]
        for entry in (
            [],
            {},
            [digest, 9],
            ["?", 0, True],
            [digest, True, True],
            [digest, 9, 0],
            [digest, 8, False],
            [digest, -1, True],
            [digest, 9.0, True],
        ):
            with self.subTest(entry=entry):
                self.raises("INVALID_ARGUMENT", cloud.create, "other", {"file": entry})
        for path in (
            "../bad",
            "/tmp",
            "dir//app",
            "name\\app",
            ".env",
            "id.P8",
            "a" * 256,
            "src",
            "src/File",
            "SRC/other",
            "src/file/sub",
            "cafe\u0301",
            "dir/\ud800",
        ):
            with self.subTest(path=path):
                self.raises(
                    "INVALID_ARGUMENT",
                    cloud.create,
                    "other",
                    {"src/file": self.file, "café": self.file, path: self.file},
                )
        for objects in ([], {digest: -1}, {digest: False}, {digest: 0}, {digest: 1 << 26}, {digest.upper(): 1}):
            self.raises("INVALID_ARGUMENT", cloud.missing, objects)
        self.raises("INVALID_ARGUMENT", cloud.create, "../test", self.files)
        self.raises("INVALID_ARGUMENT", cloud.create, "main", {}, self.base)
        self.raises("INVALID_ARGUMENT", cloud.create, "main", self.files, self.base, "\ud800")
        self.assertEqual(cloud.stats()["revisions"], 1)

    def test_preview_merges_lines_preserving_modes_and_newlines_without_writes(self):
        left = self.main.commit(self.base, {"main": "A\r\nb\r\nc\r\n", "left": "one"})["revision"]
        right = self.work.commit(self.base, {"main": "a\r\nb\r\nC\r\n", "right": "two"})["revision"]
        before = cloud.stats()
        plan = cloud.merge("main", "work", left, right, preview=True)
        self.assertFalse(plan["merged"])
        self.assertEqual(plan["revision"], left)
        self.assertEqual(plan["paths"], ["main", "right"])
        self.assertEqual(plan["conflicts"], [])
        self.assertEqual(cloud.stats(), before)
        merged = cloud.merge("main", "work", left, right, note="both")
        self.assertTrue(merged["merged"])
        self.assertEqual(merged["ancestor"], self.base)
        self.assertEqual(merged["paths"], plan["paths"])
        self.assertEqual(self.main.read("main")["text"], "A\r\nb\r\nC\r\n")
        self.assertEqual(self.main.read("left")["text"], "one")
        self.assertEqual(self.main.read("right")["text"], "two")
        self.assertEqual(self.main.history()["history"][0]["note"], "both")
        self.assertEqual(self.work.status()["revision"], right)
        self.assertEqual(cloud.stats()["objects"], before["objects"] + 1)
        retry = cloud.merge("main", "work", merged["revision"], right)
        self.assertFalse(retry["merged"])
        self.assertEqual(retry["revision"], merged["revision"])
        self.assertEqual(retry["paths"], [])

    def test_conflicting_preview_and_failed_commit_publish_nothing(self):
        left = self.main.commit(self.base, {"main": "A\r\nb\r\nc\r\n", "script": "one", "new": "1"})["revision"]
        right = self.work.commit(self.base, {"main": "a\r\nb\r\nC\r\n", "script": "two", "new": "2"})["revision"]
        before = cloud.stats()
        plan = cloud.merge("main", "work", left, right, preview=True)
        self.assertEqual(plan["conflicts"], ["new", "script"])
        self.assertEqual(plan["paths"], ["main"])
        err = self.raises("MERGE_CONFLICT", cloud.merge, "main", "work", left, right)
        self.assertEqual(err.details["conflicts"], plan["conflicts"])
        self.assertEqual(cloud.stats(), before)
        self.assertEqual(self.main.status()["revision"], left)

    def test_binary_mode_and_deletion(self):
        binary = upload(b"\xff\x00")
        left = cloud.create("main", {"script": self.file, "main": self.file}, self.base)["revision"]
        right = cloud.create("work", {"script": [*binary[:2], True]}, self.base)["revision"]
        result = cloud.merge("main", "work", left, right)
        self.assertEqual(result["paths"], ["main", "script"])
        self.assertEqual(cloud.manifest("main")["files"], {"script": binary})

    def test_binary_delete_and_ambiguous_lines_conflict(self):
        start = cloud.create(
            "main",
            {
                "binary": upload(b"\x00\nB\nC"),
                "drop": self.file,
                "repeat": upload(b"x\nx\ny\n"),
                "insert": self.file,
            },
            self.base,
        )["revision"]
        self.main.fork("feature")
        left = cloud.create(
            "main",
            {"binary": upload(b"a\nB\nC"), "repeat": upload(b"x\ny\n"), "insert": upload(b"x\na\r\nb\r\nc\r\n")},
            start,
        )["revision"]
        right = store.Workspace("feature").commit(
            start, {"binary": "\x00\nB\nD", "drop": "new", "repeat": "x\nx\nY\n", "insert": "y\na\r\nb\r\nc\r\n"}
        )["revision"]
        plan = cloud.merge("main", "feature", left, right, preview=True)
        self.assertEqual(plan["conflicts"], ["binary", "drop", "insert", "repeat"])

    def test_cross_branch_tree_aliases_are_conflicts(self):
        left = self.main.commit(self.base, {"src/Foo": "a", "src/Second": "a", "asset": "a", "café": "a"})[
            "revision"
        ]
        right = self.work.commit(self.base, {"Src/Bar": "b", "asset/b": "b", "cafe\u0301": "b"})["revision"]
        err = self.raises("MERGE_CONFLICT", cloud.merge, "main", "work", left, right)
        self.assertCountEqual(
            err.details["conflicts"],
            ["src/Foo", "src/Second", "Src/Bar", "asset", "asset/b", "café", "cafe\u0301"],
        )

    def test_followup_uses_second_parent_even_after_fork_and_revert(self):
        first = self.work.commit(self.base, {"main": "v1"})["revision"]
        merged = cloud.merge("main", "work", self.base, first)["revision"]
        self.main.fork("review")
        self.work.fork("next")
        review = store.Workspace("review")
        target = review.commit(merged, {"main": "a\r\nb\r\nc\r\n"})["revision"]
        source = store.Workspace("next").commit(first, {"side": "new"})["revision"]
        later = cloud.merge("review", "next", target, source)
        self.assertEqual(later["ancestor"], first)
        self.assertEqual(later["paths"], ["side"])
        self.assertEqual(review.read("main")["text"], "a\r\nb\r\nc\r\n")
        updated = self.work.commit(first, {"main": "v2"})["revision"]
        self.raises("MERGE_CONFLICT", cloud.merge, "review", "work", later["revision"], updated)
        self.assertTrue(cloud.merge("main", "work", merged, updated)["merged"])
        self.assertEqual(self.main.read("main")["text"], "v2")

    def test_identical_edits_record_integration(self):
        left = self.main.commit(self.base, {"main": "same"})["revision"]
        right = self.work.commit(self.base, {"main": "same"})["revision"]
        result = cloud.merge("main", "work", left, right)
        self.assertEqual(result["paths"], [])
        later = self.work.commit(right, {"main": "update"})["revision"]
        self.assertEqual(cloud.merge("main", "work", result["revision"], later)["ancestor"], right)
        self.assertEqual(self.main.read("main")["text"], "update")

    def test_reject_criss_cross_with_two_best_bases(self):
        left = self.main.commit(self.base, {"left": "one"})["revision"]
        right = self.work.commit(self.base, {"right": "two"})["revision"]
        self.main.fork("old")
        a = cloud.merge("main", "work", left, right)["revision"]
        b = cloud.merge("work", "old", right, left)["revision"]
        self.raises("AMBIGUOUS_ANCESTOR", cloud.merge, "main", "work", a, b)

    def test_no_implicit_head_or_unrelated_merges(self):
        other = cloud.create("extra", self.files)["revision"]
        self.raises("UNRELATED_WORKSPACES", cloud.merge, "main", "extra", self.base, other)
        self.raises("INVALID_ARGUMENT", cloud.merge, "main", "main", self.base, self.base)
        self.raises("INVALID_ARGUMENT", cloud.merge, "main", "work", self.base, self.base, 0)
        right = self.work.commit(self.base, {"other": "v1"})["revision"]
        self.raises("STALE_WORKSPACE", cloud.merge, "main", "work", self.base, self.base)
        self.raises("STALE_WORKSPACE", cloud.merge, "main", "work", None, right)
        self.raises("STALE_WORKSPACE", cloud.merge, "main", "work", self.base, None)

    def test_parallel_merges_only_advance_head_once_and_can_retry(self):
        self.main.fork("other")
        revisions = {
            name: store.Workspace(name).commit(self.base, {name: "new"})["revision"] for name in ("work", "other")
        }
        gate = threading.Barrier(2)

        def apply(name):
            gate.wait(timeout=3)
            try:
                return cloud.merge("main", name, self.base, revisions[name])["revision"]
            except Failure as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(zip(revisions, pool.map(apply, revisions)))
        current = self.main.status()["revision"]
        self.assertCountEqual(results.values(), ["STALE_WORKSPACE", current])
        retry = next(name for name, r in results.items() if r != current)
        self.assertTrue(cloud.merge("main", retry, current, revisions[retry])["merged"])
        self.assertEqual(self.main.files()["files"], ["main", "other", "script", "work"])

    def test_source_moving_during_merge_comparison_aborts_publication(self):
        left = self.main.commit(self.base, {"main": "A\r\nb\r\nc\r\n"})["revision"]
        right = self.work.commit(self.base, {"main": "a\r\nb\r\nC\r\n"})["revision"]
        combine = cloud._merge_text

        def advance(*args):
            self.work.commit(right, {"more": "fresh"})
            return combine(*args)

        with patch.object(cloud, "_merge_text", side_effect=advance):
            self.raises("STALE_WORKSPACE", cloud.merge, "main", "work", left, right)
        self.assertEqual(self.main.status()["revision"], left)
        self.assertEqual(self.work.read("more")["text"], "fresh")
        self.assertEqual(cloud.stats()["objects"], 4)

    def test_second_parent_failure_rolls_back_tree_head_and_generated_blob(self):
        left = self.main.commit(self.base, {"main": "A\r\nb\r\nc\r\n"})["revision"]
        right = self.work.commit(self.base, {"main": "a\r\nb\r\nC\r\n"})["revision"]
        with store.connect(write=True) as db:
            db.execute("""CREATE TRIGGER fail BEFORE INSERT ON merge_parents
                BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
        before = cloud.stats()
        self.raises("STATE_IO", cloud.merge, "main", "work", left, right)
        self.assertEqual(self.main.status()["revision"], left)
        self.assertEqual(cloud.stats(), before)

    def test_concurrent_uploads_deduplicate(self):
        body = b"parallel upload"
        with ThreadPoolExecutor(max_workers=4) as pool:
            records = list(pool.map(upload, [body] * 8))
        self.assertTrue(all(record == records[0] for record in records))
        self.assertEqual(cloud.stats()["objects"], 2)
