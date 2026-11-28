"""Offline native Git comparison for uninitialized linked-worktree gitlinks."""

from pathlib import Path
import os
import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import seed


GIT = os.environ.get("STRATA_TEST_GIT", shutil.which("git"))
MODULE = "modules/nested child"


class GitlinkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=os.environ.get("STRATA_TEST_TEMP", Path.cwd()))
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        settings = self.root / "gitconfig"
        settings.write_text("[protocol]\n\tallow = never\n")
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(settings),
                   GIT_TERMINAL_PROMPT="0")
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cache = self.root / "cache"
        self.addCleanup(self.remove_seeds)
        self.source = self.root / "module-source"
        self.repo = self.root / "repo"
        self.source.mkdir()
        self.repo.mkdir()
        for tree in (self.source, self.repo):
            self.git("init", "-q", cwd=tree)
            self.git("config", "user.name", "Fixture", cwd=tree)
            self.git("config", "user.email", "local@example.invalid", cwd=tree)
        payload = self.source / "payload"
        payload.write_text("committed module bytes\n")
        self.git("add", "payload", cwd=self.source)
        self.git("commit", "-qm", "module fixture", cwd=self.source)
        self.oid = self.git("rev-parse", "HEAD", cwd=self.source).stdout.strip()
        self.git("remote", "add", "origin", str(self.root / "super-origin"))
        modules = self.repo / ".gitmodules"
        modules.write_text(f'[submodule "fixture"]\n\tpath = {MODULE}\n\turl = ../module-source\n')
        self.git("add", ".gitmodules")
        self.git("update-index", "--add", "--cacheinfo", "160000",
                 self.oid.decode(), MODULE)
        self.git("commit", "-qm", "superproject fixture")
        self.git("branch", "managed-ref")
        self.git("branch", "stock-ref")

    def git(self, *args, cwd=None, check=True):
        return subprocess.run([GIT, "-C", cwd or self.repo, *map(str, args)], check=check,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def remove_seeds(self):
        for root in self.cache.glob("*/*/tree"):
            seed._discard(root)

    def add_stock(self):
        target = self.root / "stock"
        self.git("worktree", "add", "--quiet", "--", target, "stock-ref")
        return target

    def add_managed(self):
        target = self.root / "managed"
        self.assertTrue(seed.warm(self.repo, self.cache, "managed-ref", git=GIT))
        self.assertTrue(seed.try_add(
            self.repo, target, "managed-ref", self.cache, git=GIT, quiet=True
        ))
        return target

    def check_pair(self, native, managed):
        expected_gitlink = b"160000 " + self.oid + b" 0\t" + os.fsencode(MODULE) + b"\0"
        for checkout, branch in ((native, b"stock-ref\n"), (managed, b"managed-ref\n")):
            self.assertEqual(self.git("branch", "--show-current", cwd=checkout).stdout, branch)
            self.assertEqual(self.git("ls-files", "--stage", "-z", "--", MODULE, cwd=checkout).stdout,
                             expected_gitlink)
            self.assertEqual(self.git("--no-optional-locks", "status", "--porcelain",
                                      cwd=checkout).stdout, b"")
            self.assertEqual(list((checkout / MODULE).iterdir()), [])
            self.assertFalse((checkout / MODULE / ".git").exists())
            self.assertEqual(self.git("submodule", "status", cwd=checkout).stdout,
                             b"-" + self.oid + b" " + os.fsencode(MODULE) + b"\n")
        self.assertEqual((managed / ".gitmodules").read_bytes(), (native / ".gitmodules").read_bytes())
        for path in ("modules", MODULE):
            self.assertEqual(stat.S_IMODE((native / path).stat().st_mode),
                             stat.S_IMODE((managed / path).stat().st_mode))

    def test_index_permissions_refs_move_remove_and_uninitialized_update(self):
        self.assertNotEqual(self.git("cat-file", "-e", self.oid.decode(), check=False).returncode, 0)
        previous = os.umask(0o027)
        try:
            native = self.add_stock()
            managed = self.add_managed()
        finally:
            os.umask(previous)
        self.check_pair(native, managed)
        self.assertEqual(stat.S_IMODE((managed / MODULE).stat().st_mode), 0o750)
        expected = self.git("submodule", "update", "--no-fetch", cwd=native)
        actual = self.git("submodule", "update", "--no-fetch", cwd=managed)
        self.assertEqual(actual.stdout, expected.stdout)
        self.assertEqual(list((managed / MODULE).iterdir()), [])
        for tree in (native, managed):
            moved = tree.with_name(tree.name + "-moved")
            self.git("worktree", "move", tree, moved)
            self.assertTrue((moved / MODULE).is_dir())
            self.git("worktree", "remove", moved)
            self.assertFalse(moved.exists())
        self.assertEqual(self.git("worktree", "list", "--porcelain").stdout.count(b"worktree "), 1)
        self.assertFalse((self.repo / ".git" / "modules").exists())

    def test_initialized_dirty_parent_is_private_and_native_init_remains_isolated(self):
        self.git("-c", "protocol.file.allow=always", "submodule", "update", "--init", "--no-fetch")
        main_payload = self.repo / MODULE / "payload"
        main_payload.write_text("dirty original module\n")
        (self.repo / MODULE / "untracked").write_text("private source work\n")
        (self.repo / ".gitmodules").write_text("dirty tracked superproject file")
        native = self.add_stock()
        managed = self.add_managed()
        self.check_pair(native, managed)
        for tree in (native, managed):
            self.git("submodule", "init", "--", MODULE, cwd=tree)
            # The configured local URL exists, but it cannot clone until the
            # subsequent explicit native command allows the file transport.
            denied = self.git("submodule", "update", "--no-fetch", cwd=tree, check=False)
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn(b"transport 'file' not allowed", denied.stderr)
            self.git("-c", "protocol.file.allow=always", "submodule", "update", "--no-fetch", cwd=tree)
            self.assertEqual((tree / MODULE / "payload").read_bytes(),
                             (self.source / "payload").read_bytes())
            self.assertFalse((tree / MODULE / "untracked").exists())
            module_admin = self.git("rev-parse", "--absolute-git-dir", cwd=tree / MODULE)
            linked_admin = self.git("rev-parse", "--absolute-git-dir", cwd=tree)
            self.assertTrue(module_admin.stdout.startswith(linked_admin.stdout.rstrip() + b"/modules/"))
            self.assertEqual(self.git("status", "--porcelain", cwd=tree).stdout, b"")
            refused = self.git("worktree", "remove", tree, check=False)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn(b"containing submodules", refused.stderr)
            self.git("worktree", "remove", "--force", tree)
        self.assertEqual(main_payload.read_text(), "dirty original module\n")
        self.assertEqual((self.repo / MODULE / "untracked").read_text(), "private source work\n")
        self.assertEqual((self.repo / ".gitmodules").read_text(), "dirty tracked superproject file")

    def test_configured_recursion_relative_worktree_links_and_filters_fall_through(self):
        managed = self.add_managed()
        self.git("worktree", "remove", managed)
        for key in ("submodule.recurse", "worktree.useRelativePaths"):
            self.git("config", key, "true")
            self.assertFalse(seed.warm(self.repo, self.cache, "managed-ref", git=GIT))
            self.assertFalse(seed.try_add(
                self.repo, managed, "managed-ref", self.cache, git=GIT, quiet=True
            ))
            self.git("config", "--unset", key)
        marker = self.root / "executed"
        self.git("config", "filter.external.smudge", f"touch '{marker}'; cat")
        (self.repo / ".gitattributes").write_text(".gitmodules filter=external\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "select a filter")
        self.assertFalse(seed.warm(self.repo, self.cache, git=GIT))
        self.assertFalse(marker.exists())

    def test_gitlink_with_post_checkout_and_empty_worktree_config(self):
        self.git("config", "extensions.worktreeConfig", "true")
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        marker = self.root / "hook-events"
        hook.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$PWD" "$@" >> {shlex.quote(str(marker))}\n'
        )
        hook.chmod(0o755)
        self.assertTrue(seed.warm(self.repo, self.cache, "managed-ref", git=GIT))
        self.assertFalse(marker.exists())
        managed = self.add_managed()
        native = self.add_stock()
        self.check_pair(native, managed)
        expected = []
        for tree in (managed, native):
            commit = self.git("rev-parse", "HEAD", cwd=tree).stdout.strip()
            expected.extend((os.fsencode(tree), b"0" * len(commit), commit, b"1"))
        self.assertEqual(marker.read_bytes().splitlines(), expected)
        for tree in (managed, native):
            self.git("worktree", "remove", tree)

        self.git("config", "--worktree", "test.fixture", "populated")
        self.assertFalse(seed.warm(self.repo, self.cache, "managed-ref", git=GIT))
        self.assertFalse(seed.try_add(
            self.repo, managed, "managed-ref", self.cache, git=GIT, quiet=True
        ))
        self.assertEqual(marker.read_bytes().splitlines(), expected)

    def test_nonempty_checkout_gitlink_rejects_seed(self):
        private_git = seed._private_git

        def nonempty(git, repo, *args, **kwargs):
            result = private_git(git, repo, *args, **kwargs)
            if args[-2:] == ("checkout-index", "--all"):
                root = Path(kwargs["env"]["GIT_WORK_TREE"])
                (root / MODULE / "unexpected").touch()
            return result

        with patch.object(seed, "_private_git", side_effect=nonempty):
            self.assertFalse(seed.warm(self.repo, self.cache, git=GIT))
        self.assertEqual(list(self.cache.glob("*/*/tree")), [])


if __name__ == "__main__":
    unittest.main()
