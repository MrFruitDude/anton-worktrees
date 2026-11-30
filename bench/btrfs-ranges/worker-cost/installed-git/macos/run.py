#!/usr/bin/env python3
"""Run only from a fresh private directory on APFS beside the two named binaries."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

LAUNCHCTL = """#!/bin/sh
case "$1" in
  print) test -f "$HOME/loaded" && cat "$HOME/loaded" || { echo 'Could not find service' >&2; exit 113; } ;;
  bootstrap) test -f "$3" && printf ' path = %s\n' "$3" > "$HOME/loaded" ;;
  bootout) rm "$HOME/loaded" ;;
  *) exit 82 ;;
esac
"""


def invoke(env, home, *args):
    result = subprocess.run(args, cwd=home, env=env, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"{args[0]} {args[1:]} exited {result.returncode}: {result.stderr}")
    return result.stdout.rstrip("\n")


def check(binary, route):
    with tempfile.TemporaryDirectory(prefix="profile-", dir=Path.cwd()) as directory:
        root = Path(directory)
        home, state, tools = (root / name for name in ("home", "state", "tools"))
        home.mkdir()
        tools.mkdir()
        fake = tools / "launchctl"
        fake.write_text(LAUNCHCTL)
        fake.chmod(0o755)
        env = {
            "HOME": str(home), "STRATA_HOME": str(state), "PATH": f"{tools}:/usr/bin:/bin",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
            "STRATA_TRACE": str(root / "hits"), "SHELL": "/bin/sh", "LC_ALL": "C",
        }
        version = invoke(env, home, binary, "--version")
        invoke(env, home, binary, "install")
        assert (home / "loaded").is_file(), "launchctl stub was not used"
        apple_git = invoke(env, home, "/usr/bin/git", "--version")
        brew_git = invoke(env, home, "/opt/homebrew/bin/git", "--version")
        assert apple_git != brew_git
        adapter = state / "bin" / "git"
        installed_cli = home / ".local" / "bin" / "strata-worktrees"
        assert os.path.samefile(adapter, installed_cli) and not os.path.samefile(adapter, binary)
        manager = binary if route == "standalone" else installed_cli
        env["PATH"] = f"{adapter.parent}:{tools}:/opt/homebrew/bin:/usr/bin:/bin"
        shim_version = invoke(env, home, adapter, "--version")
        assert shim_version == brew_git
        repo, checkout = root / "source", root / "linked"
        invoke(env, home, adapter, "init", "-q", "--initial-branch=main", repo)
        payload = hashlib.shake_256(b"Anton native installed identity fixture v1").digest(256 * 1024)
        main_file = repo / "asset.bin"
        main_file.write_bytes(payload)
        invoke(env, home, adapter, "-C", repo, "add", "asset.bin")
        invoke(env, home, adapter, "-C", repo, "-c", "user.name=Fixture", "-c",
               "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
        invoke(env, home, manager, "register", repo)
        warm = [json.loads(line) for line in invoke(env, home, manager, "warm").splitlines()]
        assert {"warm": True} in warm
        native = "/opt/homebrew/bin/git"
        invoke(env, home, adapter, "-C", repo, "worktree", "add", "--detach", "--", checkout, "HEAD")
        hit_log = root / "hits"
        hits = hit_log.read_text().splitlines() if hit_log.exists() else []
        assert hits in ([], ["seed-hit"])
        head = invoke(env, home, native, "-C", checkout, "rev-parse", "HEAD")
        assert head == invoke(env, home, native, "-C", repo, "rev-parse", "HEAD")
        assert invoke(env, home, native, "-C", checkout, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
        clean = invoke(env, home, native, "-C", checkout, "--no-optional-locks", "status", "--porcelain")
        linked_file = checkout / "asset.bin"
        mode = oct(linked_file.stat().st_mode & 0o777)
        assert linked_file.read_bytes() == payload and mode == "0o644" and not clean
        stamp = linked_file.stat()
        with linked_file.open("r+b") as opened:
            opened.write(bytes([payload[0] ^ 1]))
        os.utime(linked_file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert linked_file.stat().st_mtime_ns == stamp.st_mtime_ns
        dirty = invoke(env, home, native, "-C", checkout, "--no-optional-locks", "status", "--porcelain")
        assert dirty == " M asset.bin" and main_file.read_bytes() == payload
        return {
            "version": version, "route": route, "configured_git": shim_version,
            "alternative_git": apple_git, "warm": warm, "trace_entries": hits,
            "checkout_detached_head_matches_source": True, "bytes": len(payload),
            "content_sha256": hashlib.sha256(payload).hexdigest(), "mode": mode,
            "first_status_clean": True, "restored_mtime_edit_status": dirty,
            "source_unchanged": True, "installed_alias_same_inode_as_adapter": True,
            "launchctl_stub_used": True,
        }


if __name__ == "__main__":
    rc6, rc7 = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
    outcomes = [check(binary, route) for binary in (rc6, rc7) for route in ("standalone", "installed")]
    print(json.dumps(outcomes, indent=2))
    assert [outcome["trace_entries"] for outcome in outcomes] == [[], ["seed-hit"], ["seed-hit"], ["seed-hit"]]
