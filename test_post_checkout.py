"""Compare seeded hook handling with stock Git using disposable repositories."""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import seed


HERE = Path(__file__).resolve().parent
GIT = shutil.which("git")


HOOK_HELPER = r"""
import json, os, pathlib, stat, subprocess, sys

root = pathlib.Path.cwd()
marker = (root / ".git").read_text()
admin = pathlib.Path(marker.removeprefix("gitdir: ").strip())
lock = admin / "locked"
record = json.dumps(dict(
    args=sys.argv[1:],
    git_environment={k: v for k, v in os.environ.items() if k.startswith("GIT_")},
    cwd=str(root),
    stdout_is_tty=os.isatty(1),
    stderr_is_tty=os.isatty(2),
    stdin_hex=os.read(0, 4096).hex(),
    stdin_is_device=stat.S_ISCHR(os.fstat(0).st_mode),
    checkout_exists=(root / "tracked").is_file(),
    registered=any(item == ("worktree " + str(root)).encode() for item in subprocess.check_output(
        ["git", "worktree", "list", "--porcelain", "-z"]
    ).split(b"\0")),
    lock_reason=lock.read_text().strip() if lock.exists() else None,
    initial_bytes=(root / "tracked").read_text(),
    link=os.readlink(root / "link"),
    executable=subprocess.check_output(["./run.sh"]).decode(),
))
with pathlib.Path(os.environ["HOOK_RECORD"]).open("a") as handle:
    handle.write(record + "\n")
(root / "tracked").write_text("hook private edit\n")
print("post-checkout stdout", flush=True)
print("post-checkout stderr", file=sys.stderr, flush=True)
sys.exit(int(os.environ["HOOK_STATUS"]))
"""


class HookSemantics(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=os.environ.get("STRATA_TEST_TEMP", Path.cwd()))
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "home").mkdir()
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.target = self.root / "checkout"
        self.record = self.root / "hook.jsonl"
        trace = self.root / "trace"
        self.env = dict(
            HOME=str(self.root / "home"), PATH=os.environ["PATH"], LC_ALL="C",
            GIT_CONFIG_NOSYSTEM="1", STRATA_HOME=str(self.root / "state"),
            STRATA_TRACE=str(trace), HOOK_RECORD=str(self.record), HOOK_STATUS="0",
            HOOK_PYTHON=sys.executable, HOOK_HELPER=str(self.root / "helper.py"),
            GIT_CONFIG_COUNT="3", GIT_CONFIG_KEY_0="safe.bareRepository",
            GIT_CONFIG_VALUE_0="explicit", GIT_CONFIG_KEY_1="maintenance.auto",
            GIT_CONFIG_VALUE_1="false", GIT_CONFIG_KEY_2="gc.auto",
            GIT_CONFIG_VALUE_2="0", GIT_OPTIONAL_LOCKS="0",
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.trace = trace
        self.addCleanup(self.clean_seeds)
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "tracked").write_text("committed bytes\n")
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "file").write_text("child\n")
        (self.repo / "link").symlink_to("tracked")
        run = self.repo / "run.sh"
        run.write_text("#!/bin/sh\nprintf 'executable bytes\\n'\n")
        run.chmod(0o755)
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.git("branch", "topic")
        (self.repo / "tracked").write_text("user source edit\n")
        (self.root / "helper.py").write_text(HOOK_HELPER)
        hook = self.repo / ".git/hooks/post-checkout"
        hook.write_text('#!/bin/sh\nexec "$HOOK_PYTHON" "$HOOK_HELPER" "$0" "$@"\n')
        hook.chmod(0o755)
        self.strata("register", self.repo)

    def clean_seeds(self):
        for path in (self.root / "state").glob("seeds/*/*/*/tree"):
            seed._discard(path)

    def git(self, *args):
        return subprocess.check_output([GIT, "-C", self.repo, *args], env=self.env)

    def strata(self, *args):
        return subprocess.check_output([sys.executable, HERE / "strata.py", *args], env=self.env)

    def warm(self, expected=True):
        self.assertIs(json.loads(self.strata("warm"))["warm"], expected)
        self.assertFalse(self.record.exists(), "seed warming ran the real hook")

    def run_case(self, *, code, locked, detached, with_override, nested=False):
        self.env["HOOK_STATUS"] = str(code)
        cwd = self.repo / "sub" if nested else self.repo
        args = ["-C", cwd]
        if with_override:
            args.extend(["-c", "checkout.workers=0"])
        args.extend(["worktree", "add"])
        if locked:
            args.extend(["--lock", "--reason", "test reason"])
        if detached:
            args.append("--detach")
        args.extend(["--", self.target, "HEAD" if detached else "topic"])
        expected_hits = 0 if nested else 1
        reference = None
        self.warm()
        for command in ([GIT], [sys.executable, HERE / "strata.py", "dispatch", GIT]):
            result = subprocess.run(
                [*command, *args], env=self.env, capture_output=True,
                input=b"caller input must not reach Git hook\n",
            )
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertTrue(self.target.is_dir())
            records = self.record.read_text().splitlines()
            self.assertEqual(len(records), 1)
            record = json.loads(records[0])
            self.assertIs(record["checkout_exists"], True)
            self.assertIs(record["registered"], True)
            self.assertEqual(record["cwd"], str(self.target))
            self.assertEqual(record["stdin_hex"], "")
            self.assertIs(record["stdin_is_device"], True)
            self.assertEqual(record["lock_reason"], "test reason" if locked else None)
            self.assertEqual(record["initial_bytes"], "committed bytes\n")
            self.assertEqual(record["link"], "tracked")
            self.assertEqual(record["executable"], "executable bytes\n")
            oid = self.git("rev-parse", "HEAD").decode().strip()
            self.assertEqual(record["args"][1:], ["0" * len(oid), oid, "1"])
            if with_override:
                self.assertIn("checkout.workers", record["git_environment"]["GIT_CONFIG_PARAMETERS"])
            else:
                self.assertNotIn("GIT_CONFIG_PARAMETERS", record["git_environment"])
            self.assertNotIn("GIT_DIR", record["git_environment"])
            self.assertNotIn("GIT_WORK_TREE", record["git_environment"])
            self.assertEqual((self.target / "tracked").read_text(), "hook private edit\n")
            self.assertEqual((self.repo / "tracked").read_text(), "user source edit\n")
            self.assertEqual(stat.S_IMODE((self.target / "run.sh").stat().st_mode), 0o755)
            observed = result.stdout, result.stderr, record
            if reference is None:
                reference = observed
            else:
                self.assertEqual(observed, reference)
            self.git("worktree", "remove", "--force", "--force", self.target)
            self.record.unlink()
        hits = self.trace.read_text().splitlines() if self.trace.exists() else []
        self.assertEqual(hits, ["seed-hit"] * expected_hits)

    def test_success_unlocked_with_t3_override(self):
        self.git("config", "extensions.worktreeConfig", "true")
        self.run_case(code=0, locked=False, detached=False, with_override=True)

    def test_failure_1_unlocked_with_t3_override(self):
        self.run_case(code=1, locked=False, detached=False, with_override=True)

    def test_failure_13_locked_with_t3_override(self):
        self.run_case(code=13, locked=True, detached=False, with_override=True)

    def test_locked_detached_without_override(self):
        self.run_case(code=0, locked=True, detached=True, with_override=False)

    def test_subdirectory_uses_the_stock_hook_context(self):
        self.run_case(code=13, locked=False, detached=True, with_override=True, nested=True)

    def test_other_checkout_hooks_are_ineligible(self):
        for name in ("reference-transaction", "post-index-change"):
            path = self.repo / ".git/hooks" / name
            path.write_text('#!/bin/sh\ntouch "$HOOK_RECORD"\n')
            path.chmod(0o755)
            self.warm(False)
            path.unlink()

    def test_hook_configuration_and_conditional_config_are_ineligible(self):
        for name, value in (("core.hooksPath", "false"), ("includeIf.onbranch:topic.path", "other")):
            self.git("config", name, value)
            self.warm(False)
            self.git("config", "--unset", name)

    def test_maintenance_does_not_invoke_real_hook(self):
        self.strata("maintain")
        self.assertFalse(self.record.exists())

    def test_repositories_with_checkout_filters_remain_ineligible(self):
        (self.repo / ".gitattributes").write_text("tracked filter=fixture\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "filter is now active")
        self.git("config", "filter.fixture.smudge", 'touch "$HOOK_RECORD"; cat')
        self.warm(False)


if __name__ == "__main__":
    unittest.main()
