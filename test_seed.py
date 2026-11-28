"""Native worktree checkout, safety and Git compatibility regressions."""

import errno
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import seed


GIT = shutil.which("git")


class SeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("STRATA_TEST_TEMP", Path.cwd()))
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.cache = self.root / "cache"
        self.addCleanup(self.remove_seeds)
        self.git("init", "-q")
        for key, value in (("user.name", "Test"), ("user.email", "test@example.com"),
                           ("core.autocrlf", "false"), ("core.filemode", "true")):
            self.git("config", key, value)
        (self.repo / "regular").write_bytes(b"original\n")
        (self.repo / "run.sh").write_bytes(b"#!/bin/sh\n")
        (self.repo / "run.sh").chmod(0o755)
        (self.repo / "sym").symlink_to("regular")
        (self.repo / ".gitattributes").write_text("regular text eol=crlf\n")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.git("branch", "topic")
        if not seed.warm(self.repo, self.cache, git=GIT):
            if seed.DARWIN or seed.LINUX and self.git_fs_is_btrfs():
                self.fail("native filesystem or checkout eligibility probe failed")
            self.skipTest("requires APFS or Btrfs test storage and Git's GIT_ATTR_* variables")

    def git_fs_is_btrfs(self):
        return subprocess.check_output(["stat", "-f", "-c", "%T", self.root]).strip() == b"btrfs"

    def git(self, *args, cwd=None, check=True):
        return subprocess.run(
            [GIT, "-C", str(cwd or self.repo), *map(str, args)], check=check,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

    def fast(self, name, ref="HEAD", **kwargs):
        return seed.try_add(self.repo, self.root / name, ref, self.cache, git=GIT, quiet=True, **kwargs)

    def remove_seeds(self):
        if self.cache.is_dir():
            for root in self.cache.glob("*/*/tree"):
                seed._discard(root)

    def test_unpopulated_worktree_config_extension(self):
        self.git("config", "extensions.worktreeConfig", "true")
        self.assertTrue(seed.warm(self.repo, self.cache, git=GIT))
        self.assertTrue(self.fast("configured", "topic"))
        linked = self.root / "configured"
        self.assertEqual(self.git("status", "--porcelain", cwd=linked).stdout, b"")
        self.git("config", "--worktree", "core.autocrlf", "true", cwd=linked)
        self.assertFalse(seed.warm(linked, self.cache, git=GIT))
        self.git("config", "--worktree", "core.autocrlf", "true")
        self.assertFalse(self.fast("configured-fallback"))
        self.assertFalse((self.root / "configured-fallback").exists())

    def test_materializes_detached_clean_checkout(self):
        normal = self.root / "normal"
        native = self.root / "native"
        self.git("worktree", "add", "-q", "--", normal, "HEAD")
        (self.repo / "regular").write_text("dirty\n")
        (self.repo / "untracked").write_text("keep in source")
        self.assertTrue(self.fast("native"))
        for filename in ("regular", "run.sh", ".gitattributes"):
            self.assertEqual((native / filename).read_bytes(), (normal / filename).read_bytes())
            self.assertEqual(stat.S_IMODE((native / filename).stat().st_mode),
                             stat.S_IMODE((normal / filename).stat().st_mode))
        self.assertEqual(os.readlink(native / "sym"), "regular")
        self.assertFalse((native / "untracked").exists())
        self.assertFalse(self.git("status", "--porcelain", cwd=native).stdout)
        self.assertEqual(self.git("rev-parse", "HEAD", "ORIG_HEAD", cwd=native).stdout,
                         self.git("rev-parse", "HEAD", "ORIG_HEAD", cwd=normal).stdout)
        self.assertEqual(self.git("symbolic-ref", "-q", "HEAD", cwd=native, check=False).returncode, 1)
        (native / "regular").write_text("edited independently")
        self.assertEqual((normal / "regular").read_bytes(), b"original\r\n")
        self.git("worktree", "remove", "--force", native)

    def test_packaged_t3_shape_attaches_and_preserves_lock(self):
        target = self.root / "a worktree"
        overrides = {"GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_0": "safe.bareRepository",
                     "GIT_CONFIG_VALUE_0": "explicit", "GIT_CONFIG_KEY_1": "maintenance.auto",
                     "GIT_CONFIG_VALUE_1": "false", "GIT_CONFIG_KEY_2": "gc.auto",
                     "GIT_CONFIG_VALUE_2": "0", "GIT_OPTIONAL_LOCKS": "0",
                     "GIT_PROGRESS_DELAY": "0", "GIT_TERMINAL_PROMPT": "0"}
        with patch.dict(os.environ, overrides):
            self.assertTrue(self.fast(target.name, "topic", locked=True, reason="t3-create-123"))
        self.assertEqual(self.git("symbolic-ref", "HEAD", cwd=target).stdout, b"refs/heads/topic\n")
        self.assertFalse(self.git("status", "--porcelain", cwd=target).stdout)
        listing = self.git("worktree", "list", "--porcelain", "-z").stdout
        self.assertIn(b"locked t3-create-123\0", listing)
        self.assertFalse(self.fast("cannot-check-out-twice", "topic"))
        self.git("worktree", "unlock", target)
        self.git("worktree", "remove", target)

    def test_cold_ref_and_config_changes_fall_through(self):
        self.git("config", "core.autocrlf", "true")
        self.assertFalse(self.fast("reconfigured"))
        self.git("config", "core.autocrlf", "false")
        (self.repo / "regular").write_text("new commit")
        self.git("add", "regular")
        self.git("commit", "-qm", "different tree")
        self.assertFalse(self.fast("cold"))
        self.assertFalse((self.root / "cold").exists())
        self.assertTrue(seed.warm(self.repo, self.cache, git=GIT))
        self.assertTrue(self.fast("warm-again"))
        self.assertEqual((self.root / "warm-again" / "regular").read_bytes(), b"new commit")

    def test_nondefault_git_stat_settings_fall_through(self):
        for key, value in (("core.trustctime", "false"), ("core.checkStat", "minimal")):
            with self.subTest(key=key):
                self.git("config", key, value)
                self.assertFalse(seed.warm(self.repo, self.cache, git=GIT))
                self.assertFalse(self.fast("custom-stat"))
                self.assertFalse((self.root / "custom-stat").exists())
                self.git("config", "--unset", key)

    def test_first_status_checks_same_size_edit_with_restored_mtime(self):
        if seed.LINUX:
            # Select the Btrfs snapshot path, which preserves inode numbers.
            for i in range(384):
                (self.repo / f"file-{i}").touch()
            self.git("add", ".")
            self.git("commit", "-qm", "cross snapshot threshold")
            self.assertTrue(seed.warm(self.repo, self.cache, git=GIT))

        checkout = seed._inspect(GIT, self.repo, "HEAD", seed._mount_mode(self.root))
        bundle = next(self.cache.glob(f"*/{checkout.key}"))
        source = (bundle / "tree" / "regular").stat()
        # Establish that the seed mtime precedes the published index's second.
        time.sleep(max(0, source.st_mtime_ns // 1_000_000_000 + 1.05 - time.time()))
        self.assertTrue(self.fast("edited"))
        target = self.root / "edited"
        path = target / "regular"
        before = path.stat()
        if seed.LINUX:
            self.assertEqual(before.st_ino, source.st_ino)
        self.assertGreater(before.st_mtime_ns, source.st_mtime_ns)
        debug = self.git("ls-files", "--debug", "--", "regular", cwd=target).stdout
        self.assertIn(b"ctime: 0:0\n", debug)
        self.assertIn(b"mtime: 0:0\n", debug)
        self.assertIn(b"size: 0\t", debug)

        path.write_bytes(b"modified\r\n")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(path.stat().st_size, before.st_size)
        self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
        # A later Git invocation can change effective stat checks. The first
        # status still needs to observe the edit before the index is refreshed.
        result = self.git("-c", "core.trustctime=false", "--no-optional-locks",
                          "status", "--porcelain", cwd=target)
        self.assertEqual(result.stdout, b" M regular\n")
        self.git("worktree", "remove", "--force", target)

    @unittest.skipUnless(seed.DARWIN, "requires macOS ACL inheritance")
    def test_macos_inherited_acl_falls_through_for_target_and_cache(self):
        parent = self.root / "acl-parent"
        parent.mkdir()
        who = pwd.getpwuid(os.getuid()).pw_name
        subprocess.run(["/bin/chmod", "+a", f"user:{who} allow readattr,file_inherit,directory_inherit",
                        parent], check=True)
        target_parent = parent / "inherited"
        target_parent.mkdir()
        self.assertIn(b"inherited allow readattr",
                      subprocess.check_output(["/bin/ls", "-lde", target_parent]))

        target = target_parent / "checkout"
        self.assertFalse(self.fast("acl-parent/inherited/checkout"))
        self.assertFalse(target.exists())
        self.assertFalse(list(target_parent.iterdir()))
        listing = self.git("worktree", "list", "--porcelain").stdout
        self.assertNotIn(os.fsencode(target), listing)
        self.assertFalse(seed.warm(self.repo, target_parent / "cache", git=GIT))

        self.git("worktree", "add", "-q", "--detach", "--", target, "HEAD")
        self.assertIn(b"inherited allow readattr",
                      subprocess.check_output(["/bin/ls", "-le", target / "regular"]))
        self.git("worktree", "remove", target)

    def test_hook_runs_only_at_checkout_and_filters_fall_through(self):
        post_checkout = self.repo / ".git" / "hooks" / "post-checkout"
        marker = self.root / "hook-invoked"
        post_checkout.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        post_checkout.chmod(0o755)
        self.assertTrue(seed.warm(self.repo, self.cache, git=GIT))
        self.assertFalse(marker.exists())
        self.assertTrue(self.fast("with-hook"))
        self.assertTrue(marker.exists())
        marker.unlink()
        post_checkout.unlink()
        (self.repo / ".gitattributes").write_text("regular filter=external\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "select filter")
        self.git("config", "filter.external.smudge", f"touch '{marker}'; cat")
        self.assertFalse(seed.warm(self.repo, self.cache, git=GIT))
        self.assertFalse(marker.exists())

    def test_branch_conditional_config_falls_through(self):
        conditional = self.root / "conditional-config"
        conditional.write_text("[core]\n\tautocrlf = true\n")
        self.git("config", "includeIf.onbranch:topic.path", conditional)
        self.assertFalse(seed.warm(self.repo, self.cache, git=GIT))
        self.assertFalse(self.fast("different-config", "topic"))

    def test_warm_never_borrows_user_worktree_contents(self):
        cache = self.root / "new-cache"
        (self.repo / "regular").write_text("private user work")
        (self.repo / "untracked").write_text("private untracked")
        self.assertTrue(seed.warm(self.repo, cache, git=GIT))
        self.addCleanup(lambda: [seed._discard(root) for root in cache.glob("*/*/tree")])
        target = self.root / "isolated"
        self.assertTrue(seed.try_add(self.repo, target, "HEAD", cache, git=GIT, quiet=True))
        self.assertEqual((target / "regular").read_bytes(), b"original\r\n")
        self.assertFalse((target / "untracked").exists())

    def test_target_race_does_not_clobber_or_leave_branch_registered(self):
        target = self.root / "racing"
        original = seed._rename_new

        def create_competing_path(src, dst):
            if dst == target:
                target.mkdir()
                (target / "precious").write_text("do not clobber")
            return original(src, dst)

        with patch.object(seed, "_rename_new", create_competing_path):
            self.assertFalse(self.fast(target.name, "topic"))
        self.assertEqual((target / "precious").read_text(), "do not clobber")
        self.assertNotIn(b"[topic]", self.git("worktree", "list").stdout)
        self.assertFalse(list(self.root.glob(".strata-worktree-*")))

    def test_stale_registration_defers_to_git(self):
        target = self.root / "gone"
        self.git("worktree", "add", "-q", "--", target, "HEAD")
        shutil.rmtree(target)
        self.assertFalse(self.fast(target.name, "topic"))
        self.assertFalse(target.exists())

    def test_repair_error_retains_published_tree_without_replay(self):
        target = self.root / "published"
        with patch.object(seed, "_publish_gitdir", side_effect=OSError(errno.EIO, "injected failure")):
            with self.assertRaises(seed.SeedError):
                self.fast(target.name)
        self.assertEqual((target / "regular").read_bytes(), b"original\r\n")
        self.git("worktree", "repair", target)
        self.git("worktree", "unlock", target)
        self.git("worktree", "remove", target)

    def test_publishing_does_not_repair_a_sibling_registration(self):
        sibling = self.root / "sibling"
        self.git("worktree", "add", "-q", "--", sibling, "HEAD")
        pointer = self.repo / ".git" / "worktrees" / sibling.name / "gitdir"
        pointer.write_bytes(os.fsencode(self.root / "broken") + b"\n")
        old = pointer.read_bytes()
        self.assertTrue(self.fast("isolated-publication"))
        self.assertEqual(pointer.read_bytes(), old)

    def test_corrupt_index_is_rejected(self):
        index = next(self.cache.glob("*/*/index"))
        index.chmod(0o600)
        index.write_bytes(b"bad index")
        index.chmod(0o400)
        self.assertFalse(self.fast("unusable"))
        self.assertFalse((self.root / "unusable").exists())

    @unittest.skipUnless(seed.LINUX, "requires Btrfs")
    def test_discard_retries_after_readonly_subvolume_refusal(self):
        tree = next(self.cache.glob("*/*/tree"))
        subvolume_delete = seed._create_subvolume
        attempts = []

        def reject_sealed(path, *, delete=False):
            self.assertTrue(delete)
            sealed = bool(seed._btrfs_flags(path) & seed.BTRFS_READ_ONLY)
            attempts.append(sealed)
            if sealed:
                raise OSError(errno.EROFS, os.strerror(errno.EROFS))
            return subvolume_delete(path, delete=True)

        with patch.object(seed, "_create_subvolume", side_effect=reject_sealed):
            seed._discard(tree)
        self.assertEqual(attempts, [True, False])
        self.assertFalse(tree.exists())


if __name__ == "__main__":
    unittest.main()
