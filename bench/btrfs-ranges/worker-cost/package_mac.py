"""Verify an official RC5 to RC6 upgrade through a disposable macOS install."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import random
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time

LABEL = "io.github.strata-worktrees.maintenance"
ARCHIVE = "anton-worktrees-aarch64-apple-darwin.tar.gz"
GIT = "/opt/homebrew/bin/git"


def sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def run(*args, env=None):
    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError((args, result.returncode, result.stderr))
    return result.stdout


def unpack(package, evidence):
    archive = package / ARCHIVE
    sidecar = package / f"{ARCHIVE}.sha256"
    assert sha(archive) == evidence["archive_sha256"]
    assert sha(sidecar) == evidence["sidecar_sha256"]
    check_hash, check_name = sidecar.read_text().split()
    assert check_hash == evidence["archive_sha256"] and check_name.lstrip("*") == ARCHIVE
    with tarfile.open(archive) as tar:
        member = tar.getmember("strata-worktrees")
        alias = tar.getmember("anton-worktrees")
        assert member.isfile() and alias.issym() and alias.linkname == "strata-worktrees"
        binary = package / "verified-binary"
        with binary.open("wb") as output:
            output.write(tar.extractfile(member).read())
        binary.chmod(0o700)
    assert run(binary, "--version").strip() == f"strata-worktrees {evidence['tag'][1:]}"
    return binary


def launch_stub():
    home = Path(os.environ["HOME"])
    assert (home / "fixture-marker").is_file()
    marker = home / "fixture-loaded"
    plist = home / f"Library/LaunchAgents/{LABEL}.plist"
    domain = f"gui/{os.getuid()}"
    args = sys.argv[2:]
    if args == ["print", f"{domain}/{LABEL}"]:
        if marker.exists():
            print(f"path = {plist}")
        else:
            print("Could not find service", file=sys.stderr)
            return 113
    elif args == ["bootstrap", domain, str(plist)]:
        assert plist.is_file()
        marker.touch()
    elif args == ["bootout", f"{domain}/{LABEL}"]:
        marker.unlink()
    else:
        raise ValueError("unexpected launchctl arguments in fixture")
    with (home / "launch-events").open("a") as events:
        events.write(args[0] + "\n")
    return 0


def qualify(root, old, new, evidence):
    home, state, bin_dir = (root / label for label in ("home", "state", "fixture-bin"))
    home.mkdir(mode=0o700)
    bin_dir.mkdir(mode=0o700)
    (home / "fixture-marker").touch()
    profile = home / ".zprofile"
    profile.write_text("# disposable fixture\n")
    fake_launch = bin_dir / "launchctl"
    command = shlex.join((sys.executable, str(Path(__file__).resolve()), "--fixture-launchctl"))
    fake_launch.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
    fake_launch.chmod(0o700)
    trace = root / "seed-trace"
    env = dict(HOME=str(home), STRATA_HOME=str(state), SHELL="/bin/zsh", LANG="C",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               PATH=f"{bin_dir}:/opt/homebrew/bin:/usr/bin:/bin", STRATA_TRACE=str(trace))
    installed = home / ".local/bin/anton-worktrees"
    current = state / "current/strata-worktrees"
    shim = state / "current/git"
    plist = home / f"Library/LaunchAgents/{LABEL}.plist"
    source, control = root / "source", root / "control"
    registry = state / "repositories.json"
    original = random.Random(26).randbytes(256 << 10)

    def cmd(*args):
        return run(*args, env=env)

    def git(repo, *args):
        return cmd(GIT, "-C", repo, *args)

    def deploy(binary, release):
        cmd(binary, "install")
        assert installed.is_symlink() and sha(installed) == sha(current) == sha(binary)
        assert shim.stat().st_ino == current.stat().st_ino
        assert cmd(installed, "--version").strip() == f"strata-worktrees {release[1:]}"
        assert cmd(shim, "--version") == cmd(GIT, "--version")
        settings = plistlib.loads(plist.read_bytes())
        assert settings["ProgramArguments"] == [str(current), "maintain"]
        assert settings["EnvironmentVariables"]["STRATA_HOME"] == str(state)
        assert (home / "fixture-loaded").exists()
        return sha(installed)

    def hits():
        return trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0

    def checkout(repo, label, expected_hit):
        target = root / f"checkout-{label}"
        before = hits()
        start = time.perf_counter_ns()
        cmd(shim, "-C", repo, "worktree", "add", "--detach", target, "HEAD")
        elapsed = (time.perf_counter_ns() - start) / 1e6
        assert hits() - before == int(expected_hit)
        assert git(target, "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD")
        assert git(target, "status", "--porcelain") == ""
        asset = target / "asset"
        assert asset.read_bytes() == original
        assert (target / "asset-link").readlink() == Path("asset")
        inode = asset.stat().st_ino
        assert inode != (repo / "asset").stat().st_ino and asset.stat().st_nlink == 1
        with asset.open("r+b") as stream:
            stream.write(bytes([original[0] ^ 1]))
        assert asset.stat().st_ino == inode
        assert (repo / "asset").read_bytes() == original
        assert git(target, "status", "--porcelain") == " M asset\n"
        git(target, "restore", "--", "asset")
        assert git(target, "status", "--porcelain") == "" and asset.read_bytes() == original
        moved = root / f"moved-{label}"
        git(repo, "worktree", "move", target, moved)
        assert git(moved, "status", "--porcelain") == ""
        git(repo, "worktree", "remove", moved)
        assert not moved.exists() and git(repo, "status", "--porcelain") == ""
        return dict(label=label, elapsed_ms=elapsed, seed_hit=expected_hit,
                    clean=True, tracked_edit_detected=True, edits_isolated=True,
                    symbolic_link_preserved=True, moved_and_removed=True)

    cmd(GIT, "init", "-qb", "main", source)
    (source / "asset").write_bytes(original)
    (source / "asset-link").symlink_to("asset")
    git(source, "add", ".")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "Fixture")
    cmd(GIT, "clone", "-q", "--no-local", source, control)

    old_hash = deploy(old, evidence["old"]["tag"])
    old_stock = checkout(control, "rc5-stock", False)
    cmd(installed, "register", source)
    saved_registry = registry.read_bytes()
    assert json.loads(saved_registry) == {str(source / ".git"): str(source)}
    prior_warm = [json.loads(line) for line in cmd(installed, "warm").splitlines()]
    assert any(item.get("warm") for item in prior_warm)
    index = list((state / "seeds").rglob("index.sha256"))
    (seed,) = index
    saved_seed = (seed.stat().st_ino, seed.read_bytes())
    old_seed = checkout(source, "rc5-seed", True)

    new_hash = deploy(new, evidence["new"]["tag"])
    assert old_hash != new_hash and registry.read_bytes() == saved_registry
    assert (seed.stat().st_ino, seed.read_bytes()) == saved_seed
    new_stock = checkout(control, "rc6-stock", False)
    new_seed = checkout(source, "rc6-retained-seed", True)
    assert registry.read_bytes() == saved_registry
    assert (seed.stat().st_ino, seed.read_bytes()) == saved_seed

    cmd(installed, "clear-seeds")
    cmd(installed, "uninstall")
    assert not installed.exists() and not plist.exists() and not (home / "fixture-loaded").exists()
    assert not (state / "bin/git").exists()
    assert profile.read_text() == "# disposable fixture\n"
    assert registry.read_bytes() == saved_registry
    events = (home / "launch-events").read_text().splitlines()
    assert 1 <= events.count("bootstrap") == events.count("bootout") <= 2
    return dict(installed_binary_sha256=[old_hash, new_hash], installer_manager="fixture-only launchctl stub",
                launch_manager_events=events, existing_enrollment_preserved=True,
                previous_seed_reused_without_rewarm=True, cold_unregistered_stock_forwarded=True,
                uninstall_removed_shim_and_agent_and_preserved_profile_and_enrollment=True,
                checkouts=[old_stock, old_seed, new_stock, new_seed])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("scratch", "old", "new", "evidence", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    assert sys.platform == "darwin" and os.uname().machine == "arm64"
    scratch = args.scratch.resolve()
    device = run("/bin/df", "-P", scratch).splitlines()[-1].split()[0]
    assert "APFS" in run("/usr/sbin/diskutil", "info", device)
    evidence = json.loads(args.evidence.read_text())
    assert [evidence[n]["tag"] for n in ("old", "new")] == ["v0.2.0-rc.5", "v0.2.0-rc.6"]
    old = unpack(args.old.resolve(), evidence["old"])
    new = unpack(args.new.resolve(), evidence["new"])
    with tempfile.TemporaryDirectory(dir=scratch, prefix="upgrade-") as folder:
        result = qualify(Path(folder), old, new, evidence)
    result.update(status="PASSED", filesystem="APFS", release_assets=evidence,
                  model=run("/usr/sbin/sysctl", "-n", "hw.model").strip(),
                  macos=run("/usr/bin/sw_vers", "-productVersion").strip(),
                  architecture="arm64", git=run(GIT, "--version").strip())
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fixture-launchctl"]:
        sys.exit(launch_stub())
    main()
