from contextlib import closing
import os
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from linux_bench import unique_extent_bytes
import linux_worker
from linux_worker import scan


@unittest.skipUnless(sys.platform == "linux", "Linux worker")
class WorkerTest(unittest.TestCase):
    def setUp(self):
        parent = os.environ.get("READY_TEST_TMP", Path.home())
        temporary = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.state_dir = self.base / "state"
        with linux_worker.root_fd(self.base) as fd:
            if linux_worker.mount_type(linux_worker.mount_id(fd)) != b"btrfs":
                self.skipTest("disposable worker fixture needs Btrfs")
        self.payload = random.Random(135).randbytes(64 * 1024)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, *args])

    def fixture(self, relative="nested/payload", trees=2):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.payload)
        path.chmod(0o755)
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        return [self.repo] + [self.add_tree(f"tree-{index}") for index in range(trees)]

    def add_tree(self, name):
        tree = self.base / name
        self.git("worktree", "add", "-q", "--detach", str(tree), "HEAD")
        return tree

    def scan(self, **kwargs):
        return scan(self.repo, state_dir=self.state_dir, **kwargs)

    def test_physical_sharing_preserves_metadata_and_open_handles(self):
        copies = self.fixture()
        files = [tree / "nested/payload" for tree in copies]
        dest = files[-1]
        os.setxattr(dest, b"user.strata-test", b"private metadata")
        os.utime(dest, ns=(1045187542111000000, 1157876813987000000))
        before = unique_extent_bytes(files)
        metadata_before = dest.stat()
        with dest.open("r+b", buffering=0) as writer, dest.open("rb", buffering=0) as reader:
            result = self.scan()
            self.assertEqual(result["bytes_accepted"], len(self.payload) * 2)
            self.assertEqual(unique_extent_bytes(files), len(self.payload))
            self.assertEqual(before, len(self.payload) * 3)
            metadata_after = dest.stat()
            for field in ("st_ino", "st_mode", "st_uid", "st_gid", "st_nlink", "st_size",
                          "st_atime_ns", "st_mtime_ns", "st_ctime_ns"):
                self.assertEqual(getattr(metadata_before, field), getattr(metadata_after, field), field)
            self.assertEqual(os.getxattr(dest, b"user.strata-test"), b"private metadata")
            self.assertEqual(reader.read(), self.payload)
            writer.write(b"private edit")
            reader.seek(0)
            self.assertTrue(reader.read().startswith(b"private edit"))
        self.assertEqual(files[0].read_bytes(), self.payload)

    def test_bounded_progress_persists_across_invocations(self):
        files = [tree / "nested/payload" for tree in self.fixture(trees=1)]
        before = unique_extent_bytes(files)
        results = [self.scan(max_files=1, max_bytes=4096) for _ in range(len(self.payload) // 4096)]
        self.assertEqual(results[0]["bytes_accepted"], 4096)
        self.assertTrue(results[0]["limited"])
        self.assertTrue(all(item["files_checked"] <= 1 and item["bytes_submitted"] <= 4096 for item in results))
        self.assertEqual(results[-1]["status"], "complete")
        self.assertEqual(sum(item["reindexed_worktrees"] for item in results[1:]), 0)
        self.assertEqual(sum(item["bytes_accepted"] for item in results), len(self.payload))
        self.assertEqual(unique_extent_bytes(files), before // 2)
        with patch.object(linux_worker, "tracked", side_effect=AssertionError("idle read index")), \
                patch.object(linux_worker, "file_fd", side_effect=AssertionError("idle opened payload")), \
                patch.object(linux_worker, "prune_pending", side_effect=AssertionError("idle pruned queue")):
            idle = self.scan()
        self.assertEqual(idle["status"], "idle")
        self.assertEqual(idle["files_checked"], 0)

    def test_index_budget_resumes(self):
        trees = self.fixture(trees=3)
        for index in range(len(trees)):
            result = self.scan(max_indexes=1)
            self.assertEqual(result['reindexed_worktrees'], 1)
            self.assertEqual(result['limited'], index + 1 < len(trees))
            self.assertEqual(result["files_checked"], int(index > 0))
        self.assertEqual(self.scan(max_indexes=1)['status'], 'idle')
        self.assertEqual(unique_extent_bytes(tree / "nested/payload" for tree in trees), len(self.payload))

    def test_legacy_queue_skips_donor_rows_and_preserves_partial_work(self):
        self.fixture(trees=1)
        first = self.scan(max_files=1, max_bytes=4096)
        self.assertEqual(first["bytes_accepted"], 4096)
        path = next(self.state_dir.glob("strata-worktree-worker/*-v2.sqlite3"))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA user_version=0")
            db.execute("UPDATE files SET pending=1 WHERE root=?", (os.fsencode(self.repo),))

        result = self.scan(max_files=1, max_bytes=4096)
        self.assertEqual(result["reindexed_worktrees"], 0)
        self.assertEqual(result["files_checked"], 1)
        self.assertEqual(result["bytes_accepted"], 4096)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute(
                "SELECT pending, offset FROM files ORDER BY id"
            ).fetchall(), [(0, 0), (1, 8192)])

    def test_new_registered_root_only_ingests_new_index(self):
        copies = self.fixture(trees=1)
        self.scan()
        copies.append(self.add_tree("late arrival"))
        result = self.scan()
        self.assertEqual(result["reindexed_worktrees"], 1)
        self.assertEqual(result["files_checked"], 1)
        self.assertEqual(unique_extent_bytes(tree / "nested/payload" for tree in copies), len(self.payload))

    def test_changed_file_does_not_hold_the_queue(self):
        copies = self.fixture()
        self.assertTrue(self.scan(max_files=2, max_bytes=4096)["limited"])
        dirty = copies[1] / "nested/payload"
        changed = self.payload[:-1] + bytes([self.payload[-1] ^ 1])
        dirty.write_bytes(changed)
        result = self.scan()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(dirty.read_bytes(), changed)
        self.assertEqual(unique_extent_bytes(tree / "nested/payload" for tree in (copies[0], copies[2])),
                         len(self.payload))

    def test_unchanged_index_refresh_can_find_new_equal_bytes(self):
        copies = self.fixture(trees=1)
        dest = copies[-1] / "nested/payload"
        dest.write_bytes(random.Random(134).randbytes(len(self.payload)))
        self.assertEqual(self.scan()["bytes_accepted"], 0)
        dest.write_bytes(self.payload)
        self.assertEqual(self.scan()["status"], "idle")
        self.assertEqual(self.scan(refresh=True)["bytes_accepted"], len(self.payload))
        self.assertEqual(unique_extent_bytes(tree / "nested/payload" for tree in copies), len(self.payload))

    def test_relative_symlink_is_preserved_without_following(self):
        copies = self.fixture(trees=1)
        dest = copies[-1] / "nested/payload"
        outside = self.base / "outside"
        outside.write_bytes(self.payload)
        dest.unlink()
        dest.symlink_to("../../outside")
        self.assertEqual(self.scan()["bytes_submitted"], 0)
        self.assertEqual(os.readlink(dest), "../../outside")
        self.assertEqual(outside.read_bytes(), self.payload)
        self.assertEqual(unique_extent_bytes([outside, copies[0] / "nested/payload"]), 2 * len(self.payload))

    def test_kernel_rechecks_bytes_changed_by_a_live_writer(self):
        copies = self.fixture(trees=1)
        dest = copies[-1] / "nested/payload"
        start = Event()
        finished = Event()
        actual_deduplicate = linux_worker.deduplicate
        different = random.Random(42).randbytes(len(self.payload))

        def write():
            if start.wait(5):
                with dest.open("r+b", buffering=0) as writer:
                    writer.write(different)
                finished.set()

        def deduplicate(source, destination, offset, length):
            start.set()
            self.assertTrue(finished.wait(5))
            return actual_deduplicate(source, destination, offset, length)

        thread = Thread(target=write)
        thread.start()
        try:
            with patch.object(linux_worker, "deduplicate", side_effect=deduplicate):
                result = self.scan()
        finally:
            start.set()
            thread.join(timeout=5)
        self.assertGreater(result["bytes_submitted"], 0)
        self.assertEqual(result["bytes_accepted"], 0)
        self.assertEqual(dest.read_bytes(), different)
        self.assertEqual((copies[0] / "nested/payload").read_bytes(), self.payload)

    def test_bind_mount_crossing_is_skipped_even_with_same_device(self):
        if not (shutil.which("unshare") and shutil.which("mount")):
            self.skipTest("mount-namespace tools unavailable")
        copies = self.fixture(trees=1)
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "payload").write_bytes(self.payload)
        script = 'mount --bind "$1" "$2" || exit 77; shift 2; exec "$@"'
        namespace = ["unshare", "-Urnm"]
        run_as_user = []
        if os.environ.get("STRATA_TEST_SUDO_MOUNT") == "1":
            # Hosted Ubuntu restricts user namespaces. Only the setup of this
            # disposable bind mount is privileged; the worker stays unprivileged.
            namespace = ["sudo", "-n", "unshare", "--mount", "--propagation", "private"]
            run_as_user = ["setpriv", "--reuid", str(os.getuid()), "--regid", str(os.getgid()), "--clear-groups"]
        result = subprocess.run(
            [*namespace, "sh", "-c", script, "strata-mount-test", str(outside),
             str(copies[-1] / "nested"), *run_as_user, sys.executable, str(Path(linux_worker.__file__).resolve()),
             str(self.repo), "--state-dir", str(self.state_dir)],
            capture_output=True, text=True,
        )
        if result.returncode == 77 or "unshare failed" in result.stderr:
            self.skipTest("unprivileged mount namespace unavailable")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"bytes_submitted": 0', result.stdout)
        self.assertGreater(unique_extent_bytes([outside / "payload", copies[0] / "nested/payload"]), len(self.payload))


if __name__ == "__main__":
    unittest.main()
