"""Prove requested warm recovery on a private Btrfs or APFS directory.

An optional exact pre-fix control proves the original failure. A disposable
PATH Git pauses native Git after the worker claims a request, just before or
after checkout writes the staged file. No service is installed.
"""
import argparse
from contextlib import contextmanager, suppress
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import tempfile
import time


CLAIM = "requested.in-flight.json"
REQUEST = "requested.json"
FIRST = "refs/heads/first"
LATEST = "refs/heads/latest"
STAGE_PREFIX = ".warm-building-"
STAGE_MARKER = ".anton-warm-attempt"

GATE = r"""#!/bin/sh
if [ -n "${GIT_INDEX_FILE:-}" ]; then
    for arg do
        if [ "$arg" = checkout-index ]; then
            printf '%s\n' "$GIT_INDEX_FILE" >> "$WARM_TEST_CHECKOUTS"
            if [ -z "${WARM_TEST_PAUSE:-}" ]; then break; fi
            if [ "$WARM_TEST_PAUSE" = after ]; then
                "$WARM_TEST_NATIVE_GIT" "$@" || exit
            fi
            printf '%s\n' "$GIT_INDEX_FILE" > "$WARM_TEST_MARKER"
            while [ ! -f "$WARM_TEST_RELEASE" ]; do /bin/sleep 0.05; done
            if [ -n "${WARM_TEST_LATE:-}" ]; then
                "$WARM_TEST_NATIVE_GIT" "$@" >/dev/null 2>&1
                printf '%s\n' "$?" > "$WARM_TEST_LATE"
            fi
            if [ "$WARM_TEST_PAUSE" = after ]; then exit 0; fi
            break
        fi
    done
fi
exec "$WARM_TEST_NATIVE_GIT" "$@"
"""


class Fixture:
    def __init__(self, root, binary, git):
        self.root = root
        self.binary = binary
        self.git = git
        self.repo = root / "source"
        self.state = root / "state"
        self.trace = root / "hits"
        self.gate = root / "paused"
        self.release = root / "released"
        self.checkouts = root / "git-checkout-index"
        self.late_status = root / "late-git-status"
        self.shim = root / "git"
        self.shim.write_text(GATE)
        self.shim.chmod(0o700)
        self.env = dict(
            PATH=f"{root}:/usr/bin:/bin",
            HOME=str(root),
            LC_ALL="C",
            STRATA_HOME=str(self.state),
            STRATA_TRACE=str(self.trace),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_OPTIONAL_LOCKS="0",
            GIT_AUTHOR_NAME="Fixture",
            GIT_AUTHOR_EMAIL="fixture@example.invalid",
            GIT_COMMITTER_NAME="Fixture",
            GIT_COMMITTER_EMAIL="fixture@example.invalid",
            WARM_TEST_NATIVE_GIT=str(git),
            WARM_TEST_MARKER=str(self.gate),
            WARM_TEST_RELEASE=str(self.release),
            WARM_TEST_CHECKOUTS=str(self.checkouts),
        )
        self.run(self.git, "init", "-qb", "main", self.repo)
        self.payloads = {}
        self.revisions = {}
        for ref in (FIRST, LATEST, "HEAD"):
            self.payloads[ref] = hashlib.shake_256(ref.encode()).digest(128 << 10)
            (self.repo / "file").write_bytes(self.payloads[ref])
            self.git_run("add", "file")
            self.git_run("commit", "-qm", ref)
            self.revisions[ref] = self.git_run("rev-parse", "HEAD").stdout.strip()
            if ref != "HEAD":
                self.git_run("update-ref", ref, self.revisions[ref].decode())
        assert len(set(self.revisions.values())) == 3
        self.run(self.binary, "register", self.repo)
        common = str((self.repo / ".git").resolve())
        self.cache = self.state / "seeds" / hashlib.sha256(os.fsencode(common)).hexdigest()
        self.queued = self.cache / REQUEST
        self.claimed = self.cache / CLAIM

    def run(self, *cmd, env=None):
        result = subprocess.run(cmd, cwd=self.root, env=self.env if env is None else env,
                                capture_output=True, timeout=30)
        assert result.returncode == 0, (cmd, result)
        return result

    def git_run(self, *args, env=None):
        return self.run(self.git, "-C", self.repo, *args, env=env)

    def checkout(self, name, ref, hit):
        target = self.root / name
        before = self.trace.read_bytes() if self.trace.exists() else b""
        self.run(self.binary, "dispatch", self.shim, "-C", self.repo,
                 "worktree", "add", "--detach", "--", target, ref)
        after = self.trace.read_bytes() if self.trace.exists() else b""
        assert after == before + (b"seed-hit\n" if hit else b""), (name, before, after)
        assert (target / "file").read_bytes() == self.payloads[ref]
        assert self.run(self.git, "-C", target, "rev-parse", "HEAD").stdout.strip() == self.revisions[ref]
        assert not self.run(self.git, "-C", target, "status", "--porcelain=v1").stdout
        if not hit:
            assert self.read_ref(self.queued) == ref
        return target

    def warm(self):
        return self.run(self.binary, "warm")

    @staticmethod
    def read_ref(path):
        return json.loads(path.read_text())["ref"]

    @staticmethod
    def requested(output):
        return [report["requested_warm"] for line in output.splitlines()
                if "requested_warm" in (report := json.loads(line))]

    def pause(self, ref, *, after_write=False, late=False, marker=None, release=None):
        pause = "after" if after_write else "before"
        marker = self.gate if marker is None else marker
        release = self.release if release is None else release
        env = self.env | {"WARM_TEST_PAUSE": pause, "WARM_TEST_MARKER": str(marker),
                          "WARM_TEST_RELEASE": str(release)}
        if late:
            env["WARM_TEST_LATE"] = str(self.late_status)
        process = subprocess.Popen([self.binary, "warm"], env=env,
                                   cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True)
        try:
            deadline = time.monotonic() + 15
            while not marker.exists() or not marker.read_bytes():
                assert process.poll() is None, process.communicate()
                assert time.monotonic() < deadline, "worker did not reach native checkout-index"
                time.sleep(0.02)
            index = Path(marker.read_text().strip())
            assert index.is_file() and index.is_relative_to(self.cache)
            staged = self.git_run("ls-files", "--stage",
                                  env=self.env | {"GIT_INDEX_FILE": str(index)}).stdout
            expected = self.git_run("rev-parse", f"{ref}:file").stdout.strip()
            assert staged.split()[1] == expected, (staged, expected)
            staged_file = index.parent / "tree" / "file"
            if after_write:
                assert staged_file.read_bytes() == self.payloads[ref]
            else:
                assert not staged_file.exists()
            return process
        except BaseException:
            self.kill(process)
            raise

    @staticmethod
    def kill(process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.communicate(timeout=15)
        return process.returncode

    def assert_idle(self):
        assert not self.queued.exists() and not self.claimed.exists()
        assert self.requested(self.warm().stdout) == []

    def clear(self):
        self.run(self.binary, "clear-seeds")

    def safety_controls(self):
        attempt = Path(self.gate.read_text().strip()).parent
        outside = self.root / "outside"
        outside.mkdir()
        sentinel = outside / "sentinel"
        sentinel.write_bytes(b"preserve outside data")
        mode = sentinel.stat().st_mode
        marker = outside / STAGE_MARKER
        marker.write_text("anton-warm-stage-v1\n")
        marker.chmod(0o600)

        bucket = attempt.parent
        false_prefix = bucket / (STAGE_PREFIX + "unrelated")
        unmarked = bucket / (STAGE_PREFIX + "a" * 32)
        legacy = bucket / ".strata-worktree-AbC123"
        for path in (false_prefix, unmarked, legacy):
            path.mkdir(mode=0o700)
            (path / "sentinel").write_bytes(b"preserve unrelated cache data")
        (false_prefix / STAGE_MARKER).write_bytes(marker.read_bytes())
        (false_prefix / STAGE_MARKER).chmod(0o600)
        symlink = bucket / (STAGE_PREFIX + "b" * 32)
        symlink.symlink_to(outside, target_is_directory=True)
        wrong_marker = bucket / (STAGE_PREFIX + "c" * 32)
        wrong_marker.mkdir(mode=0o700)
        (wrong_marker / STAGE_MARKER).symlink_to(marker)
        (attempt / "tree" / "outside-link").symlink_to(outside, target_is_directory=True)

        def verify():
            assert sentinel.read_bytes() == b"preserve outside data" and sentinel.stat().st_mode == mode
            assert symlink.is_symlink() and (wrong_marker / STAGE_MARKER).is_symlink()
            for path in (false_prefix, unmarked, legacy):
                assert (path / "sentinel").read_bytes() == b"preserve unrelated cache data"

        return verify

    def seed_inventory(self):
        def sealed(tree):
            if os.uname().sysname == "Linux":
                assert tree.stat().st_ino == 256
                fd = os.open(tree, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    flags, = struct.unpack("@Q", fcntl.ioctl(fd, 0x80089419, b"\0" * 8))
                finally:
                    os.close(fd)
                return bool(flags & 2)
            return bool(tree.stat().st_flags & 2)

        probes = list(self.cache.glob(".strata-worktree-*/mode"))
        abandoned = [tree for prefix in (".strata-worktree-", STAGE_PREFIX)
                     for stage in self.cache.glob(f"rust-v1/*/{prefix}*")
                     if not stage.is_symlink() and (tree := stage / "tree").is_dir()]
        complete = [tree for tree in self.cache.glob("rust-v1/*/*/tree")
                    if len(tree.parent.name) == 64 and (tree.parent / "index.sha256").is_file()]
        payload = [file for tree in abandoned for file in tree.iterdir()
                   if not file.is_symlink() and file.is_file()]
        return dict(abandoned_probes=len(probes), abandoned_builds=len(abandoned),
                    abandoned_sealed=sum(sealed(tree) for tree in abandoned),
                    abandoned_index_bytes=sum((tree.parent / "index").stat().st_size for tree in abandoned),
                    abandoned_payload_files=len(payload),
                    abandoned_payload_bytes=sum(file.stat().st_size for file in payload),
                    completed_seeds=len(complete),
                    completed_sealed=sum(sealed(tree) for tree in complete))


def interrupted(fixture, fixed, *, after_write=False):
    f = fixture
    first = f.checkout("cold-first", FIRST, False)
    process = f.pause(FIRST, after_write=after_write)
    try:
        assert not f.queued.exists() and f.claimed.exists() == fixed
        verify_controls = f.safety_controls() if fixed else None
    finally:
        assert f.kill(process) == -signal.SIGKILL
    assert f.claimed.exists() == fixed
    if fixed:
        assert f.read_ref(f.claimed) == FIRST
    after_kill = f.seed_inventory()
    restarted = f.warm()
    assert f.requested(restarted.stdout) == ([True] if fixed else []), restarted
    f.assert_idle()
    after_retry = f.seed_inventory()
    second = f.checkout("retry-first", FIRST, fixed)
    (second / "file").write_bytes(b"independent edit")
    assert (first / "file").read_bytes() == f.payloads[FIRST]
    assert (f.repo / "file").read_bytes() == f.payloads["HEAD"]
    f.clear()
    after_clear = f.seed_inventory()
    assert after_kill["abandoned_probes"] == int(not fixed) and after_kill["abandoned_builds"] == 1
    assert after_kill["abandoned_index_bytes"] > 0 and after_kill["abandoned_sealed"] == 0
    assert after_kill["abandoned_payload_files"] == int(after_write)
    assert after_kill["abandoned_payload_bytes"] == (len(f.payloads[FIRST]) if after_write else 0)
    for inventory in (after_retry, after_clear):
        for key in after_kill:
            if key.startswith("abandoned_"):
                assert inventory[key] == (0 if fixed else after_kill[key]), inventory
    assert after_kill["completed_seeds"] == after_clear["completed_seeds"] == 0
    assert after_retry["completed_seeds"] == after_retry["completed_sealed"] == (2 if fixed else 1)
    if verify_controls:
        verify_controls()
    return {"killed_signal": "SIGKILL", "claim_survived": fixed,
            "requested_warm_after_restart": fixed, "native_seed_hit": fixed, "isolated_edit": True,
            "outside_and_unknown_preserved": fixed,
            "seed_inventory": {"after_kill": after_kill, "after_retry": after_retry, "after_clear": after_clear}}


def clear_without_retry(f):
    f.checkout("cold-first", FIRST, False)
    process = f.pause(FIRST, after_write=True)
    try:
        verify_controls = f.safety_controls()
    finally:
        assert f.kill(process) == -signal.SIGKILL
    before = f.seed_inventory()
    assert before["abandoned_builds"] == before["abandoned_payload_files"] == 1
    assert before["abandoned_payload_bytes"] == len(f.payloads[FIRST])
    assert before["completed_seeds"] == 0
    f.clear()
    after = f.seed_inventory()
    assert not any(after.values())
    assert f.read_ref(f.claimed) == FIRST
    verify_controls()
    assert f.requested(f.warm().stdout) == [True]
    f.checkout("first-after-clear", FIRST, True)
    return {"claim_survived_clear": True, "outside_and_unknown_preserved": True,
            "native_seed_hit": True, "before_clear": before, "after_clear": after}


def live_orphan(f):
    f.checkout("cold-first", FIRST, False)
    process = f.pause(FIRST, after_write=True, late=True)
    replacement = None
    try:
        old_index = Path(f.gate.read_text().strip())
        process.kill()
        assert process.wait(timeout=15) == -signal.SIGKILL and not f.late_status.exists()
        marker = f.root / "replacement-paused"
        release = f.root / "replacement-release"
        replacement = f.pause(FIRST, after_write=True, marker=marker, release=release)
        new_index = Path(marker.read_text().strip())
        indexes = [Path(line) for line in f.checkouts.read_text().splitlines()]
        assert indexes == [old_index, new_index] and old_index != new_index
        assert not old_index.parent.exists()
        f.release.touch()
        deadline = time.monotonic() + 15
        while not f.late_status.exists() or not f.late_status.read_bytes():
            assert time.monotonic() < deadline, "orphan Git did not report its late result"
            time.sleep(0.02)
        process.communicate(timeout=15)
        assert int(f.late_status.read_text()) != 0
        assert (new_index.parent / "tree" / "file").read_bytes() == f.payloads[FIRST]
        release.touch()
        out, err = replacement.communicate(timeout=30)
        assert replacement.returncode == 0 and not err and f.requested(out) == [True], (out, err)
        f.checkout("first-after-orphan", FIRST, True)
        assert f.seed_inventory()["abandoned_builds"] == 0
    finally:
        if replacement is not None:
            f.kill(replacement)
        if not f.late_status.is_file():
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        process.communicate(timeout=15)
    return {"worker_only_killed": True, "late_native_checkout_rejected": True,
            "attempt_paths_distinct": True, "native_seed_hit": True}


def during_warm(fixture, kill):
    f = fixture
    f.checkout("cold-first", FIRST, False)
    process = f.pause(FIRST)
    try:
        assert f.read_ref(f.claimed) == FIRST
        f.checkout("cold-latest", LATEST, False)
        assert f.read_ref(f.queued) == LATEST
        assert f.read_ref(f.claimed) == FIRST
        if not kill:
            f.release.touch()
            out, err = process.communicate(timeout=30)
            assert process.returncode == 0 and not err and f.requested(out) == [True], (out, err)
            assert not f.claimed.exists()
    finally:
        returncode = f.kill(process)
    assert returncode == (-signal.SIGKILL if kill else 0)
    assert f.read_ref(f.queued) == LATEST
    assert f.requested(f.warm().stdout) == [True]
    f.assert_idle()
    f.checkout("latest-after-worker", LATEST, True)
    f.checkout("first-after-worker", FIRST, not kill)
    return {"newer_request_survived": True, "latest_seed_hit": True, "old_seed_hit": not kill,
            "old_worker_killed": kill}


def invalid_and_legacy(fixture):
    f = fixture
    f.cache.mkdir(parents=True, mode=0o700)
    f.cache.parent.chmod(0o700)
    untrusted = f.root / "other-git"
    executed = f.root / "other-git-executed"
    untrusted.write_text(f'#!/bin/sh\ntouch "{executed}"\n')
    untrusted.chmod(0o700)

    def write(ref, git=f.shim):
        f.queued.write_text(json.dumps({"ref": ref, "git": str(git)}))

    write("no-such-revision")
    assert f.requested(f.warm().stdout) == [False]
    f.assert_idle()
    write(FIRST, untrusted)
    assert f.requested(f.warm().stdout) == [] and not executed.exists()
    f.assert_idle()
    write("--unsafe")
    rejected = f.warm()
    assert b"unsafe queued Git reference" in rejected.stderr
    f.assert_idle()
    f.queued.write_text("{broken json")
    malformed = f.warm()
    assert b"strata maintenance skipped" in malformed.stderr
    f.assert_idle()
    source = f.root / "outside-claim"
    source.write_text(json.dumps({"ref": FIRST, "git": str(f.shim)}))
    f.queued.symlink_to(source)
    assert f.requested(f.warm().stdout) == [] and source.is_file() and not f.queued.is_symlink()
    f.assert_idle()
    write(FIRST)
    assert f.requested(f.warm().stdout) == [True]
    f.checkout("legacy-first", FIRST, True)
    f.assert_idle()
    return {"missing_revision_discarded": True, "untrusted_executable_discarded": True,
            "unsafe_ref_discarded": True, "malformed_json_discarded": True,
            "symlink_discarded": True, "legacy_request_seed_hit": True}


@contextmanager
def trial(args, binary):
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="warm-restart-") as temp:
        fixture = Fixture(Path(temp), binary, args.git)
        try:
            yield fixture
        finally:
            fixture.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("control", "candidate", "scratch", "git"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(strict=True),
                            required=name != "control")
    parser.add_argument("--filesystem", choices=("btrfs", "apfs"), required=True)
    args = parser.parse_args()
    binaries = {"candidate": args.candidate}
    if args.control:
        binaries["control"] = args.control
    result = dict(filesystem=args.filesystem, os=os.uname().sysname.lower(),
                  binaries={name: hashlib.sha256(path.read_bytes()).hexdigest()
                            for name, path in binaries.items()})
    if args.control:
        with trial(args, args.control) as fixture:
            result["control_restart"] = interrupted(fixture, fixed=False)
    for after_write in (False, True):
        with trial(args, args.candidate) as fixture:
            label = "candidate_restart_after_payload" if after_write else "candidate_restart"
            result[label] = interrupted(fixture, fixed=True, after_write=after_write)
    with trial(args, args.candidate) as fixture:
        result["clear_before_retry"] = clear_without_retry(fixture)
    with trial(args, args.candidate) as fixture:
        result["live_orphan"] = live_orphan(fixture)
    for kill in (False, True):
        with trial(args, args.candidate) as fixture:
            result["latest_while_warming_then_" + ("kill" if kill else "finish")] = during_warm(fixture, kill)
    with trial(args, args.candidate) as fixture:
        result["invalid_and_legacy"] = invalid_and_legacy(fixture)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
