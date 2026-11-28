"""Compare Git's first index and later config overrides in native linked worktrees."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shlex
import subprocess
import sys
import tempfile
import time

SECOND = 1_000_000_000
WATCHED = "watched.txt"
UNRELATED = "unrelated.txt"
OVERRIDES = {
    "default": (),
    "trustctime=false": ("-c", "core.trustctime=false"),
    "checkStat=minimal": ("-c", "core.checkStat=minimal"),
}


def call(*args, env=None):
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError(f"{args!r}: {result.stderr.decode(errors='replace')}")
    return result.stdout


def filesystem(path):
    if platform.system() == "Linux":
        return call("/usr/bin/stat", "-f", "-c", "%T", path).decode().strip()
    device = call("/bin/df", "-P", path).splitlines()[-1].split()[0]
    info = plistlib.loads(call("/usr/sbin/diskutil", "info", "-plist", os.fsdecode(device)))
    return info.get("FilesystemType") or info["FilesystemName"]


def isolated_environment(root, native):
    home = root / "home"
    home.mkdir()
    return {
        "HOME": str(home),
        "PATH": os.pathsep.join(map(str, [native.parent, "/usr/bin", "/bin"])),
        "LANG": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_OPTIONAL_LOCKS": "0",
        "STRATA_HOME": str(root / "strata"),
        "STRATA_TRACE": str(root / "seed-hits"),
    }


def index_entry(debug):
    times = re.findall(rb"(ctime|mtime): (\d+):(\d+)", debug)
    if len(times) != 2:
        raise ValueError(f"Unexpected Git index record: {debug!r}")
    return {field.decode() + "_ns": int(sec) * SECOND + int(ns) for field, sec, ns in times}


def after_second(timestamp):
    boundary = (timestamp // SECOND + 1) * SECOND
    deadline = time.monotonic() + 3
    while time.time_ns() < boundary:
        if time.monotonic() > deadline:
            raise RuntimeError("Wall clock did not cross the expected Git timestamp")
        time.sleep(max(0, (boundary - time.time_ns()) / SECOND))


def native_proxy(native, args):
    """Delay the real private Git log until its staged clone ages by a second."""
    if len(args) >= 3 and args[0] == "-C" and args[2] == "log":
        stage = Path(args[1]).parent.parent
        watched = stage / "prepared" / WATCHED
        if stage.name.startswith(".strata-worktree-") and watched.is_file():
            info = watched.stat()
            after_second(max(info.st_mtime_ns, info.st_ctime_ns))
    os.execv(native, [native, *args])


def observe(git, tree, override):
    def command(*args):
        return git(tree, *override, *args)

    status = command("status", "--porcelain=v1", "-uno").decode().splitlines()
    index = Path(os.fsdecode(command("rev-parse", "--path-format=absolute", "--git-path", "index").strip()))
    return {
        "status": status,
        "index_entry": index_entry(command("ls-files", "--debug", "--", WATCHED)),
        "index_mtime_ns": index.stat().st_mtime_ns,
    }


def unrelated_add(git, tree, override):
    (tree / UNRELATED).write_bytes(b"another text\n")
    git(tree, *override, "add", "--", UNRELATED)
    staged = git(tree, *override, "diff", "--cached", "--name-only").splitlines()
    assert staged == [UNRELATED.encode()], staged


def trial(git, tree, override, order):
    watched = tree / WATCHED
    initial = observe(git, tree, ())
    assert initial["status"] == [], initial
    before = watched.stat()
    after_second(max(before.st_ctime_ns, before.st_mtime_ns, initial["index_mtime_ns"]))
    if order == "add-before-edit":
        unrelated_add(git, tree, override)
    pre_edit = observe(git, tree, override)
    assert pre_edit["status"] == (["M  " + UNRELATED] if order == "add-before-edit" else []), pre_edit
    with watched.open("r+b") as handle:
        handle.write(b"X")
    os.utime(watched, ns=(before.st_atime_ns, before.st_mtime_ns))
    edited = watched.stat()
    assert edited.st_size == before.st_size and edited.st_ino == before.st_ino
    assert edited.st_mtime_ns == before.st_mtime_ns
    assert edited.st_ctime_ns // SECOND > before.st_ctime_ns // SECOND
    assert edited.st_ctime_ns // SECOND > initial["index_mtime_ns"] // SECOND
    assert watched.read_bytes() == b"Xriginal text\n"
    post_edit = observe(git, tree, override)
    if order == "add-after-edit":
        unrelated_add(git, tree, override)
    final = observe(git, tree, override)
    return {
        "before_file_ctime_ns": before.st_ctime_ns,
        "after_file_ctime_ns": edited.st_ctime_ns,
        "preserved_file_mtime_ns": before.st_mtime_ns,
        "initial": initial,
        "pre_edit": pre_edit,
        "post_edit": post_edit,
        "final": final,
    }


def suite(root, args, rounds, force_crossing=False):
    root.mkdir()
    native = args.git.resolve()
    env = isolated_environment(root, native)
    managed_env = dict(env)
    shim = root / "bin"
    shim.mkdir()
    (shim / "git").symlink_to(args.binary.resolve())
    managed_env["PATH"] = str(shim) + os.pathsep + env["PATH"]
    if force_crossing:
        proxy_dir = root / "proxy"
        proxy_dir.mkdir()
        proxy = proxy_dir / "git"
        command = shlex.join([sys.executable, str(Path(__file__).resolve()), "--native-proxy", str(native)])
        proxy.write_text(f"#!/bin/sh\nexec {command} \"$@\"\n")
        proxy.chmod(0o700)
        managed_env["PATH"] = os.pathsep.join([str(shim), str(proxy_dir), env["PATH"]])
    repo = root / "source"
    trace = Path(env["STRATA_TRACE"])

    def git(location, *opts):
        return call(native, "-C", location, *opts, env=env)

    call(native, "init", "-q", "-b", "main", repo, env=env)
    (repo / WATCHED).write_bytes(b"original text\n")
    (repo / UNRELATED).write_bytes(b"different text\n")
    (repo / "sym").symlink_to(WATCHED)
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "Fixture")
    call(args.binary, "register", repo, env=managed_env)
    warmed = call(args.binary, "warm", env=managed_env).decode().splitlines()
    assert warmed and all(json.loads(line)["warm"] for line in warmed), warmed

    def hit_count():
        return trace.read_bytes().splitlines().count(b"seed-hit") if trace.exists() else 0

    samples = []
    try:
        for round_id in range(rounds):
            cases = []
            for name, override in OVERRIDES.items():
                for order in ("add-after-edit", "add-before-edit"):
                    for arm in ("stock", "managed"):
                        tree = root / f"checkout-{len(cases)}"
                        hits = hit_count()
                        command = shim / "git" if arm == "managed" else native
                        opts = ("-C", repo, "worktree", "add", "--detach", "--", tree, "HEAD")
                        call(command, *opts, env=managed_env if arm == "managed" else env)
                        assert hit_count() == hits + (arm == "managed"), tree
                        cases.append((tree, name, override, order, arm))
            # All worktrees are created before this barrier. One wait is enough
            # for every paired trial, while each also verifies its own time.
            last = max(max((tree / WATCHED).stat().st_ctime_ns,
                           (tree / WATCHED).stat().st_mtime_ns) for tree, *_ in cases)
            after_second(max(last, time.time_ns()))
            for tree, name, override, order, arm in cases:
                result = trial(git, tree, override, order)
                if force_crossing and arm == "managed":
                    assert result["initial"]["index_mtime_ns"] // SECOND > (
                        result["preserved_file_mtime_ns"] // SECOND
                    ), result
                samples.append({"round": round_id + 1, "config": name, "order": order,
                                "mode": arm, "forced_managed_index_crossing": force_crossing,
                                **result})
                git(repo, "worktree", "remove", "--force", tree)
    finally:
        call(args.binary, "clear-seeds", env=managed_env)
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--git", type=Path, default=Path("/usr/bin/git"))
    parser.add_argument("--temp-dir", type=Path, default=Path.cwd())
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--forced-crossing-rounds", type=int, default=0)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.binary = args.binary.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix=".index-compat-", dir=args.temp_dir) as directory:
        root = Path(directory).resolve()
        stats = {
            "system": platform.system(),
            "architecture": platform.machine(),
            "filesystem": filesystem(root),
            "git": call(args.git, "--version").decode().strip(),
            "candidate_source_sha256": args.source_sha256,
            "candidate_binary_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
            "sample_count_per_arm_config_and_order": args.rounds,
            "forced_crossing_samples_per_arm_config_and_order": args.forced_crossing_rounds,
            "samples": suite(root / "natural", args, args.rounds),
        }
        if args.forced_crossing_rounds:
            stats["samples"] += suite(root / "forced", args, args.forced_crossing_rounds, force_crossing=True)
    args.output.write_text(json.dumps(stats, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--native-proxy"]:
        native_proxy(sys.argv[2], sys.argv[3:])
    else:
        main()
