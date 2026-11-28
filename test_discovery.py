"""Native Git fixtures for bounded linked-worktree discovery."""

from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import discovery


GIT = shutil.which("git")


@unittest.skipUnless(sys.platform == "linux" and discovery._GETDENTS and GIT,
                     "requires Linux directory cursors and Git")
class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.projects = self.root / "projects"
        self.projects.mkdir()
        self.watched = self.root / "worktrees"
        self.watched.mkdir()
        self.repo = self.projects / "project"
        self.repo.mkdir()
        self.git("init", "-q", cwd=self.repo)
        (self.repo / "sample").write_text("fixture\n")
        self.git("add", "sample", cwd=self.repo)
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--quiet", "-m", "fixture", cwd=self.repo)
        self.state = {}
        # Exercise native Git and real filesystem directory offsets on Linux
        # runners even when their temporary directories use another local FS.
        if not os.environ.get("STRATA_TEST_NATIVE_DISCOVERY"):
            patcher = patch.object(discovery, "mount_type", return_value=b"btrfs")
            patcher.start()
            self.addCleanup(patcher.stop)

    def git(self, *args, cwd=None, check=True):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        return subprocess.run([GIT, "-C", cwd or self.repo, *args], env=env, check=check,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def add(self, path, *options):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "--quiet", "--detach", *options, "--", path, "HEAD")
        return path

    def search(self, roots=None, registry=(), **options):
        return discovery.discover(
            GIT, roots if roots is not None else [self.watched, self.projects], registry,
            state=self.state, **options,
        )

    def test_requires_both_trust_roots_and_only_lists_linked_worktrees(self):
        linked = self.add(self.watched / "checkout")
        self.assertEqual(self.search([self.watched]), [])
        self.state.clear()
        self.assertEqual(self.search([self.projects]), [])
        self.state.clear()
        self.assertEqual(self.search(), [linked])

    def test_resumes_bounds_through_json_and_deduplicates_common(self):
        first = self.add(self.watched / "project" / "checkout")
        second = self.add(self.watched / "project" / "sibling")
        for i in range(170):
            (self.watched / f"file-{i}").touch()
        registry = {}
        found = []
        for _ in range(100):
            result = self.search(registry=registry, max_entries=5, max_candidates=1)
            self.assertLessEqual(len(result), 1)
            found.extend(result)
            if result:
                registry[str(self.repo / ".git")] = str(result[0])
            self.state = json.loads(json.dumps(self.state))
        self.assertEqual(len(found), 1)
        self.assertIn(found[0], (first, second))
        self.assertTrue(all("rescan_at" in root for root in self.state["scans"].values()))

    def test_does_not_enroll_removed_common_or_descend_into_repositories(self):
        self.add(self.watched / "checkout")
        self.assertEqual(self.search(registry={str(self.repo / ".git"): None}), [])
        nested = self.add(self.repo / "checkout")
        self.state.clear()
        self.assertEqual(self.search([self.projects]), [])
        self.state.clear()
        self.assertEqual(self.search([nested, self.projects]), [nested])

    def test_rejects_symlink_nonstandard_and_one_way_links(self):
        linked = self.add(self.root / "unwatched" / "checkout")
        (self.watched / "alias").symlink_to(linked, target_is_directory=True)
        fake = self.watched / "copy"
        fake.mkdir()
        shutil.copyfile(linked / ".git", fake / ".git")
        pointer = fake / ".git"
        admin = Path(os.fsdecode(pointer.read_bytes()[8:-1]))
        symlink = self.watched / "gitfile-symlink"
        symlink.mkdir()
        (symlink / ".git").symlink_to(linked / ".git")
        self.assertEqual(self.search(), [])
        self.state.clear()
        (admin / "gitdir").unlink()
        target = self.root / "back-pointer"
        target.write_bytes(os.fsencode(pointer) + b"\n")
        (admin / "gitdir").symlink_to(target)
        self.assertEqual(self.search(), [])

    def test_skips_depth_and_dependency_directories(self):
        self.add(self.watched / "project" / "nested" / "checkout")
        self.add(self.watched / "node_modules" / "checkout")
        self.assertEqual(self.search(), [])

    def test_relative_gitfiles(self):
        args = ("worktree", "add", "--quiet", "--detach", "--relative-paths", "--",
                self.watched / "relative", "HEAD")
        result = self.git(*args, check=False)
        if result.returncode and b"unknown option" in result.stderr:
            self.skipTest("Git lacks --relative-paths")
        result.check_returncode()
        self.assertEqual(self.search(), [self.watched / "relative"])


if __name__ == "__main__":
    unittest.main()
