"""A fresh checkout must invalidate a build produced after its seed was warmed."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import seed


GIT = shutil.which("git")


class CheckoutTimesTests(unittest.TestCase):
    def test_small_native_clone_timestamps(self):
        self.check_checkout_times(extra_entries=0)

    @unittest.skipUnless(seed.LINUX, "requires Btrfs snapshots")
    def test_btrfs_snapshot_timestamps(self):
        self.check_checkout_times(extra_entries=384)

    def check_checkout_times(self, *, extra_entries):
        with tempfile.TemporaryDirectory(dir=os.environ.get("STRATA_TEST_TEMP", Path.cwd())) as directory:
            root = Path(directory).resolve()
            if seed.LINUX and subprocess.check_output(["stat", "-f", "-c", "%T", root]).strip() != b"btrfs":
                self.skipTest("requires Btrfs")
            if not (seed.DARWIN or seed.LINUX):
                self.skipTest("requires APFS or Btrfs")
            with patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                                         "XDG_CONFIG_HOME": str(root / "xdg")}, clear=False):
                self.check_fixture(root, extra_entries)

    def check_fixture(self, root, extra_entries):
        repo = root / "repo"
        cache = root / "cache"
        repo.mkdir()

        def git(*args, cwd=repo):
            return subprocess.check_output([GIT, "-C", cwd, *args], stderr=subprocess.PIPE)

        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        output_dir = root / "external-build"
        output_dir.mkdir()
        output = output_dir / "result"
        output.write_bytes(b"outside checkout")
        (repo / "regular").write_bytes(b"source")
        (repo / "file-link").symlink_to(output)
        (repo / "dir-link").symlink_to(output_dir, target_is_directory=True)
        for number in range(extra_entries):
            (repo / f"file-{number}").touch()
        git("add", ".")
        git("commit", "-qm", "fixture")

        paths = ("regular", "file-link", "dir-link")

        def timestamps(tree):
            return {name: (tree / name).lstat().st_mtime_ns for name in paths}

        try:
            self.assertTrue(seed.warm(repo, cache, git=GIT))
            (source,) = cache.glob("*/*/tree")
            original = timestamps(source)
            output.touch()
            marker = output.stat().st_mtime_ns
            external_dir_time = output_dir.stat().st_mtime_ns
            self.assertLess(max(original.values()), marker)

            stock = root / "stock"
            native = root / "native"
            git("worktree", "add", "-q", "--detach", stock, "HEAD")
            self.assertTrue(seed.try_add(repo, native, "HEAD", cache, git=GIT, detach=True, quiet=True))
            if seed.LINUX:
                self.assertEqual(native.stat().st_ino == 256, extra_entries > 0)
            for checkout in (stock, native):
                self.assertTrue(all(value > marker for value in timestamps(checkout).values()))
                self.assertFalse(git("status", "--porcelain", cwd=checkout))
                self.assertEqual((checkout / "file-link").readlink(), output)
                self.assertEqual((checkout / "dir-link").readlink(), output_dir)
            self.assertEqual(timestamps(source), original)
            self.assertEqual(output.stat().st_mtime_ns, marker)
            self.assertEqual(output_dir.stat().st_mtime_ns, external_dir_time)
        finally:
            for tree in (*cache.glob("*/*/tree"), root / "native"):
                seed._discard(tree)


if __name__ == "__main__":
    unittest.main()
