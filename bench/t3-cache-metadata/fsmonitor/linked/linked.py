#!/usr/bin/env python3
"""Exercise native fsmonitor across two opt-in linked Git worktrees."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bootstrap import (TARGET, alternate, edit, fsmn_from_empty, inspect_daemon,
                       install, prepare_round, query, start_daemon, stop_daemon,
                       tree_entries, verify)
from probe import NS, PATHS, STATUS, TREE, git, inspect


def admin_dir(wt):
    return Path(os.fsdecode(git(wt, "rev-parse", "--absolute-git-dir")[0].stdout.strip()))


def running(wt):
    return git(wt, "fsmonitor--daemon", "status", check=False)[0].returncode == 0


def token_id(extension):
    token = extension[12:].split(b"\x00", 1)[0]
    assert token.startswith(b"builtin:")
    return hashlib.sha256(token.rsplit(b":", 1)[0]).hexdigest()


def oracle(wt, admin):
    alt = admin / "fixture-oracle"
    alternate(wt, alt, "read-tree", "HEAD", override_monitor=True)
    out, _, _ = alternate(wt, alt, "--no-optional-locks", *STATUS, override_monitor=True)
    alt.unlink()
    return sorted(os.fsdecode(line[3:]) for line in out.split(b"\x00")[:-1])


def warm(wt):
    rows = [alternate(wt, None, "--no-optional-locks", *STATUS) for _ in range(3)]
    assert all(row[0] == b"" for row in rows)
    return [row[2] for row in rows]


def ordinary(repo, wt, branch, admins, daemon_roots):
    _, setup_ms = git(repo, "worktree", "add", "--quiet", "-b", branch, wt, "HEAD")
    daemon_roots.append(wt)
    admin = admin_dir(wt)
    assert (wt / ".git").is_file() and admin.parent == repo / ".git" / "worktrees"
    assert git(wt, "branch", "--show-current")[0].stdout.strip().decode() == branch
    admins.append(admin)
    index = admin / "index"
    state = inspect(index)
    before = running(wt)
    first = query(wt)
    assert not first["modified_paths"]
    return {
        "worktree_add_ms": setup_ms, "index_before_first_status": state["FSMN"],
        "daemon_running_before_status": before,
        "daemon_running_after_status": running(wt),
        "first_status": first, "warm_ms": warm(wt),
    }


def prepare_candidate(wt, admin, entries, foreign=None, reserve_edit_window=False):
    index = admin / "index"
    if reserve_edit_window:
        stamp = (time.time_ns() // NS + 4) * NS + 1_000_000
        for name in PATHS:
            os.utime(wt / name, ns=(stamp, stamp))
        git(wt, "-c", "core.fsmonitor=false", "add", "--", *PATHS)
        assert git(wt, "-c", "core.fsmonitor=false", "diff", "--cached", "--name-only")[0].stdout == b""
        record = inspect(index)
        assert record["FSMN"] is None
        assert all(v["mtime_ns"] == stamp for v in record["targets"].values())
        native = index.read_bytes()
    else:
        native = prepare_round(wt, index)
    if not running(wt):
        start_daemon(wt)
    extension, token = fsmn_from_empty(wt, admin / "fixture-empty")
    rejected, proof = verify(wt, entries)
    assert not rejected
    install_ms, state = install(index, native, foreign if foreign else extension)
    return extension, {
        "token": token, "daemon_scope_sha256": token_id(extension),
        "proof": proof, "install_ms": install_ms, "installed_FSMN": state,
    }


def assert_status(wt, admin, changed):
    result = query(wt)
    expected = [TARGET] if changed else []
    assert result["modified_paths"] == oracle(wt, admin) == expected
    return result


def eligible_same_second_candidate(wt, admin, entries):
    extension, state = prepare_candidate(wt, admin, entries, reserve_edit_window=True)
    second = (wt / TARGET).stat().st_mtime_ns // NS
    time.sleep(max(0, second + 0.03 - time.time()))
    assert (time.time_ns() + 20_000_000) // NS == second
    return extension, state


def restore(wt):
    git(wt, "restore", "--staged", "--worktree", "--", TARGET)
    assert query(wt)["modified_paths"] == []


def trial(repo, wts, admins, entries):
    a, b = wts
    aa, ba = admins
    original = (a / TARGET).read_bytes()
    assert (b / TARGET).read_bytes() == original
    _, ac = prepare_candidate(a, aa, entries)
    _, bc = prepare_candidate(b, ba, entries)
    assert ac["daemon_scope_sha256"] != bc["daemon_scope_sha256"]
    a_clean, b_clean = assert_status(a, aa, False), assert_status(b, ba, False)
    a_warm, b_warm = warm(a), warm(b)

    # Resynchronize A so the actual content write still occurs in the same second.
    ax, ac_edit = eligible_same_second_candidate(a, aa, entries)
    mutation = edit(a / TARGET, original[0])
    a_edited, b_untouched = assert_status(a, aa, True), assert_status(b, ba, False)
    assert a_edited["target_invalidated_by_path"] and not a_edited["full_invalidation"]
    assert not b_untouched["target_invalidated_by_path"] and not b_untouched["full_invalidation"]
    git(a, "add", "--", TARGET)
    staged = query(a)
    assert staged["modified_paths"] == [TARGET] and staged["status_codes"] == ["M "]
    restore(a)
    assert assert_status(b, ba, False)["modified_paths"] == []
    assert (a / TARGET).read_bytes() == (b / TARGET).read_bytes() == original

    _, b_foreign = prepare_candidate(b, ba, entries, foreign=ax)
    foreign = assert_status(b, ba, False)
    assert foreign["full_invalidation"]
    prepare_candidate(b, ba, entries)

    _, a_gap_state = prepare_candidate(a, aa, entries)
    stop_daemon(a)
    inspect_daemon(b, True)
    gap_mutation = edit(a / TARGET, original[0], same_second=False)
    inspect_daemon(a, False)
    gap_a = assert_status(a, aa, True)
    gap_b = assert_status(b, ba, False)
    assert gap_a["full_invalidation"] and not gap_b["full_invalidation"]
    inspect_daemon(a, True)
    restore(a)

    _, off_state = eligible_same_second_candidate(a, aa, entries)
    off_mutation = edit(a / TARGET, original[0])
    git(repo, "config", "core.fsmonitor", "false")
    try:
        off = assert_status(a, aa, True)
        assert not off["target_invalidated_by_path"] and off["applied_event_count"] == 0
        off_sibling = assert_status(b, ba, False)
    finally:
        git(repo, "config", "core.fsmonitor", "true")
    restore(a)

    return {
        "candidate_a": ac, "candidate_b": bc, "candidate_first_a": a_clean,
        "candidate_first_b": b_clean, "candidate_warm_a": a_warm, "candidate_warm_b": b_warm,
        "isolated_edit_bootstrap": ac_edit, "isolated_edit": mutation,
        "edited_a": a_edited, "sibling_b": b_untouched,
        "staged_a": staged, "restored": True,
        "foreign_bootstrap_b": b_foreign, "foreign_token_b": foreign,
        "stopped_bootstrap_a": a_gap_state, "capture_gap_edit": gap_mutation,
        "capture_gap_a": gap_a, "capture_gap_sibling_b": gap_b,
        "configuration_off_bootstrap_a": off_state, "configuration_off_edit": off_mutation,
        "configuration_off_a": off, "configuration_off_sibling_b": off_sibling,
    }


def profile(root, source, relaxed):
    prefix = "relaxed" if relaxed else "default"
    base = root / prefix
    base.mkdir()
    repo = base / "primary"
    git(base, "clone", "-q", "--no-checkout", "--shared", source, repo)
    for key, value in {
        "index.version": "2", "index.skipHash": "false", "index.threads": "1",
        "core.fsmonitor": "true", "core.untrackedCache": "false", "core.splitIndex": "false",
        "core.trustctime": "false" if relaxed else "true",
        "core.checkstat": "minimal" if relaxed else "default",
    }.items():
        git(repo, "config", key, value)
    assert git(repo, "rev-parse", "HEAD^{tree}")[0].stdout.decode().strip() == TREE
    entries = tree_entries(repo)
    wts = [base / "work-a", base / "work-b"]
    admins = []
    cleanup = [repo]
    try:
        normal = [ordinary(repo, wt, wt.name, admins, cleanup) for wt in wts]
        assert len(set(admins)) == 2
        assert all(git(wt, "config", "core.fsmonitor")[0].stdout == b"true\n" for wt in wts)
        result = {
            "relaxed": relaxed, "separate_admin_dirs": True,
            "native": normal, **trial(repo, wts, admins, entries),
        }
    finally:
        for wt in reversed(cleanup):
            stop_daemon(wt)
    result["all_test_daemons_stopped"] = True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    a = parser.parse_args()
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard == resource.RLIM_INFINITY or hard >= 1024:
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1024), hard))
    with tempfile.TemporaryDirectory(prefix="anton-fsm-linked-", dir="/private/tmp") as temp:
        root = Path(temp)
        device = subprocess.check_output(["/bin/df", "-P", root], text=True).splitlines()[-1].split()[0]
        assert "APFS" in subprocess.check_output(["/usr/sbin/diskutil", "info", device], text=True)
        out = {
            "git": git(root, "--version")[0].stdout.decode().strip(),
            "macos": subprocess.check_output(["sw_vers", "-productVersion"], text=True).strip(),
            "filesystem": "APFS", "fixture_tree": TREE,
            "profiles": [profile(root, a.fixture.resolve(), v) for v in (False, True)],
        }
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
