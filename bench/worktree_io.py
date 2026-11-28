"""Compare Git and the registered Rust dispatch path in disposable fixtures."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import resource
import struct
import subprocess
import sys
import tempfile
import time


def command(*args, env=None):
    return subprocess.check_output(args, env=env, stderr=subprocess.PIPE, text=True)


def counters():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    own = resource.getrusage(resource.RUSAGE_SELF)
    result = dict(child_user_cpu_seconds=usage.ru_utime, child_system_cpu_seconds=usage.ru_stime,
                  harness_user_cpu_seconds=own.ru_utime, harness_system_cpu_seconds=own.ru_stime,
                  child_input_blocks=usage.ru_inblock, child_output_blocks=usage.ru_oublock)
    proc_io = Path("/proc/self/io")
    if proc_io.exists():
        values = dict(line.split(": ") for line in proc_io.read_text().splitlines())
        for name in ("rchar", "wchar", "read_bytes", "write_bytes", "cancelled_write_bytes"):
            result[f"proc_{name}"] = int(values[name])
    return result


def measure(action):
    before = counters()
    start = time.perf_counter()
    output = action()
    elapsed = time.perf_counter() - start
    after = counters()
    return {"seconds": elapsed, "delta": {key: after[key] - value
                                           for key, value in before.items()}}, output


@contextmanager
def volume(base, linux):
    if linux:
        command("chattr", "+m", base)
        yield base
        return
    mount = base / "apfs"
    mount.mkdir()
    image = base / "private.sparseimage"
    command("hdiutil", "create", "-quiet", "-size", "2g", "-fs", "APFS", "-type", "SPARSE", image)
    command("hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", mount, image)
    try:
        yield mount
    finally:
        command("hdiutil", "detach", mount)


def extents(path):
    """Get allocated Btrfs file-data addresses, rejecting encoded or unstable extents."""
    header = struct.Struct("=QQIIII")
    extent = struct.Struct("=QQQQQIIII")
    count = 128
    start = 0
    with path.open("rb") as file:
        while True:
            data = bytearray(header.size + count * extent.size)
            header.pack_into(data, 0, start, (1 << 64) - 1 - start, 1, 0, count, 0)
            fcntl.ioctl(file, 0xC020660B, data, True)
            mapped = header.unpack_from(data)[3]
            for index in range(mapped):
                logical, physical, length, _, _, flags, *_ = extent.unpack_from(
                    data, header.size + index * extent.size)
                if flags & 0x8:  # Encoded extent length is not physical length.
                    raise ValueError(f"encoded extent in {path}")
                if flags & (0x2 | 0x4):
                    raise ValueError(f"unresolved extent in {path}")
                if not flags & 0x200:  # Inline data lives inside filesystem metadata.
                    yield physical, physical + length
                start = logical + length
                if flags & 1:
                    return
            if not mapped:
                return


def union_bytes(intervals):
    end = total = 0
    for start, stop in sorted(intervals):
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total


def usage(root, linux):
    if not linux:
        values = os.statvfs(root)
        return (values.f_blocks - values.f_bfree) * values.f_frsize
    return union_bytes(span for path in root.rglob("*")
                       if not path.is_symlink() and path.is_file() for span in extents(path))


def file_phase(root, phase, paths):
    digest = hashlib.sha256()
    for index, relative in enumerate(paths):
        path = root / relative
        if phase == "read":
            digest.update(path.read_bytes())
        elif index < 2:
            with path.open("ab") as stream:
                stream.write(b"private edit")
    if phase == "read":
        print(digest.hexdigest())


def trial(args, base, arm, pair, linux):
    repo = base / "source"
    home, state = base / "home", base / "state"
    home.mkdir()
    state.mkdir(mode=0o700)
    git_bin = str(args.git)
    env = {"PATH": f"{args.git.parent}:/usr/bin:/bin", "HOME": str(home),
           "STRATA_HOME": str(state), "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "STRATA_TRACE": str(base / "hits")}
    phases, samples, worktrees = {}, {}, []
    row = dict(arm=arm, pair=pair, phases=phases, allocated=samples, worktrees=worktrees)

    def git(*values, cwd=repo):
        return command(git_bin, "-C", cwd, *values, env=env)

    def product(*values):
        return command(args.binary, *values, env=env)

    def phase(name, action):
        phases.setdefault(name, [])
        measurement, output = measure(action)
        phases[name].append(measurement)
        return output

    def snapshot(name):
        try:
            samples[name] = usage(base, linux)
        except (OSError, ValueError) as error:
            samples[name] = {"unavailable": str(error)}
        return samples[name]

    paths = [f"d{i % 32}/f{i:05}" for i in range(args.files)]
    rng = random.Random(args.seed + pair)
    expected = hashlib.sha256()
    try:
        snapshot("empty")

        def prepare():
            repo.mkdir()
            git("init", "-q", "-b", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "gc.auto", "0")
            git("config", "maintenance.auto", "false")
            for relative in paths:
                path = repo / relative
                path.parent.mkdir(exist_ok=True)
                data = rng.randbytes(args.bytes)
                expected.update(data)
                path.write_bytes(data)
            git("add", ".")
            git("-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture")

        phase("prepare", prepare)
        snapshot("source")
        if arm == "strata":
            phase("register", lambda: product("register", repo))
            row["registry"] = json.loads(product("status"))
            if str(repo / ".git") not in row["registry"]["registered"]:
                raise RuntimeError("fixture absent from registry")
            row["warm_output"] = phase("warmup", lambda: product("warm"))
        snapshot("ready")
        for index in range(args.worktrees):
            target = base / f"worktree-{index}"
            trace = Path(env["STRATA_TRACE"])
            hits = trace.read_text().count("seed-hit\n") if trace.exists() else 0
            argv = ("-C", repo, "-c", "checkout.workers=0", "worktree", "add",
                    "--detach", target, "HEAD")
            before = samples["ready" if not index else f"edited_{index - 1}"]
            launch = (lambda: command(git_bin, *argv, env=env)) if arm == "git" else (
                lambda: product("dispatch", git_bin, *argv))
            phase("create", launch)
            after = snapshot(f"created_{index}")
            hit = trace.exists() and trace.read_text().count("seed-hit\n") == hits + 1
            record = {"index": index, "path": "git" if arm == "git" else
                      ("seed-hit" if hit else "fallback")}
            worktrees.append(record)
            if isinstance(before, int) and isinstance(after, int):
                record["allocated_delta_bytes"] = after - before
            if linux:
                target_spans = [span for path in paths for span in extents(target / path)]
                record["source_target_payload_overlap_bytes"] = coverage_overlap(
                    [span for path in paths for span in extents(repo / path)], target_spans)
                if hit:
                    seed_spans = [span for tree in state.glob("seeds/*/rust-v1/*/*/tree")
                                  for path in paths for span in extents(tree / path)]
                    record["seed_target_payload_overlap_bytes"] = coverage_overlap(
                        seed_spans, target_spans)
                    if record["seed_target_payload_overlap_bytes"] != args.files * args.bytes:
                        raise RuntimeError("seed hit did not share the entire payload")
            elif "allocated_delta_bytes" in record:
                record["allocation_below_payload"] = after - before < args.files * args.bytes // 2
                if hit and not record["allocation_below_payload"]:
                    raise RuntimeError("seed hit exceeded the APFS sharing threshold")
            if phase("status_clean", lambda: git("status", "--porcelain", cwd=target)):
                raise RuntimeError("worktree did not start clean")
            worker = (sys.executable, __file__,)
            digest = phase("read", lambda: command(*worker, "_file", target, "read", *paths, env=env))
            if digest.strip() != expected.hexdigest():
                raise RuntimeError("worktree payload mismatch")
            phase("edit", lambda: command(*worker, "_file", target, "edit", *paths, env=env))
            changed = phase("status_dirty", lambda: git("status", "--porcelain", cwd=target))
            if set(changed.splitlines()) != {f" M {relative}" for relative in paths[:2]}:
                raise RuntimeError(f"unexpected modified paths: {changed!r}")
            if any((repo / path).stat().st_size != args.bytes for path in paths[:2]):
                raise RuntimeError("edit changed source")
            snapshot(f"edited_{index}")
        phase("idle", lambda: time.sleep(args.idle))
        if arm == "strata":
            row["maintain_output"] = phase("maintain", lambda: product("maintain"))
        snapshot("final")
        if linux:
            row["post_maintain_unedited_file_overlap_bytes"] = [
                coverage_overlap(list(extents(repo / paths[-1])),
                                 list(extents(base / f"worktree-{i}" / paths[-1])))
                for i in range(args.worktrees)]
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        row["error"] = str(error)
        if isinstance(error, subprocess.CalledProcessError):
            row["stderr"] = error.stderr
    finally:
        if arm == "strata" and linux:
            try:
                row["cleanup_output"] = product("clear-seeds")
            except subprocess.CalledProcessError as error:
                row["cleanup_error"] = error.stderr
            for path in state.rglob("tree"):
                if path.is_dir() and not path.is_symlink() and path.stat().st_ino == 256:
                    command("btrfs", "property", "set", "-ts", path, "ro", "false")
    return row


def coverage_overlap(left, right):
    return union_bytes(left) + union_bytes(right) - union_bytes(left + right)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--git", type=Path, default=Path("/usr/bin/git"))
    parser.add_argument("--files", type=int, default=128)
    parser.add_argument("--bytes", type=int, default=131072)
    parser.add_argument("--worktrees", type=int, default=4)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--seed", type=int, default=73)
    parser.add_argument("--idle", type=float, default=1)
    args = parser.parse_args()
    if (args.files < 3 or args.bytes < 4096 or args.worktrees < 1 or
            args.pairs < 4 or args.pairs % 2 or args.idle < 0):
        parser.error("require >=3 files, >=4096 bytes, >=1 worktree and >=4 even pairs")
    args.binary = args.binary.resolve(strict=True)
    args.git = args.git.resolve(strict=True)
    if args.git.name != "git":
        parser.error("--git must resolve to an executable named git")
    linux = sys.platform == "linux"
    if linux and command("findmnt", "-n", "-o", "FSTYPE", "-T", args.parent).strip() != "btrfs":
        parser.error("--parent must be on Btrfs")
    if not linux and sys.platform != "darwin":
        parser.error("supported hosts are Linux Btrfs and macOS APFS")
    result = {"platform": platform.platform(), "fixture": {
        key: getattr(args, key) for key in ("files", "bytes", "worktrees", "pairs", "seed", "idle")},
        "git_version": command(args.git, "--version").strip(),
        "binary_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
        "allocation_method": "FIEMAP unique unencoded non-inline data extents" if linux else
        "private APFS volume statvfs used-byte delta",
        "device_io": {"unavailable": ("user systemd scope exposes no io.stat" if linux else
                                        "no isolated backing-device I/O counter")},
        "runs": []}
    order = [("git", "strata"), ("strata", "git")] * (args.pairs // 2)
    random.Random(args.seed).shuffle(order)
    for pair, arms in enumerate(order):
        for arm in arms:
            with tempfile.TemporaryDirectory(dir=args.parent, prefix="strata-io-") as tmp:
                try:
                    with volume(Path(tmp).resolve(), linux) as base:
                        row = trial(args, base, arm, pair, linux)
                except (OSError, subprocess.CalledProcessError) as error:
                    row = dict(pair=pair, arm=arm, error=str(error),
                               stderr=getattr(error, "stderr", None))
            result["runs"].append(row)
            args.output.write_text(json.dumps(result, indent=2) + "\n")
            print(pair, arm, row.get("error", "complete"), flush=True)
    return int(any("error" in row for row in result["runs"]))


if __name__ == "__main__":
    if sys.argv[1:2] == ["_file"]:
        file_phase(Path(sys.argv[2]), sys.argv[3], sys.argv[4:])
    else:
        sys.exit(main())
