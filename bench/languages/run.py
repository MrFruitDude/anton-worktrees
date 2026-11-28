#!/usr/bin/env python3
"""Measure fresh destinations against a synced, deliberately warm fixture."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import random
import shutil
import subprocess
import tempfile
import time

SOURCE = Path(__file__).resolve().parent
MAC = platform.system() == "Darwin"


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def build(root, linux_swift=False):
    variants = {
        "c": ("cc", ["-O2", SOURCE / "driver.c", SOURCE / "native.c", *(["-lproc"] if MAC else [])], "--version"),
        "rust": ("rustc", ["-O", SOURCE / "driver.rs"], "--version"),
        **({"swift": ("swiftc", ["-O", SOURCE / "driver.swift"], "--version")} if MAC
           else {"go": ("go", ["build"], "version")}),
    }
    if linux_swift and not MAC:
        del variants["go"]
        variants["swift"] = ("swiftc", ["-O", "-import-objc-header", SOURCE / "swift_linux.h", SOURCE / "driver.swift"], "--version")
    for language, (compiler, flags, version_flag) in variants.items():
        output = ["-o", root / language]
        if language == "go":
            output.append(SOURCE / "driver_linux.go")
        subprocess.run([compiler, *flags, *output], check=True)
        yield language, command(compiler, version_flag).splitlines()[0]


def measure(args):
    # The child emits only a handful of lines, well below the pipe capacity.
    start = time.perf_counter_ns()
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as child:
        _, status, usage = os.wait4(child.pid, 0)
        elapsed = time.perf_counter_ns() - start
        child.returncode = os.waitstatus_to_exitcode(status)
        if child.returncode:
            raise subprocess.CalledProcessError(child.returncode, args[:2])
        counters = dict(line.strip().split(": ") for line in child.stdout if ": " in line)
    return {
        "wall_ns": elapsed,
        "user_cpu_s": usage.ru_utime,
        "system_cpu_s": usage.ru_stime,
        "peak_rss_bytes": usage.ru_maxrss * (1 if MAC else 1024),
        "process_io_bytes": {key: int(counters[key]) if key in counters else None
                             for key in ("read_bytes", "write_bytes", "rchar", "wchar")},
        "process_block_operations": {"input": usage.ru_inblock, "output": usage.ru_oublock},
    }


def signature(path):
    info = path.stat()
    return (hashlib.sha256(path.read_bytes()).hexdigest(), info.st_size,
            info.st_mode & 0o777, info.st_mtime_ns, info.st_uid, info.st_gid,
            tuple(os.listxattr(path)) if hasattr(os, "listxattr") else ())


def run(root, pairs, linux_swift=False):
    run_started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    versions = dict(build(root, linux_swift))
    load_before = os.getloadavg()
    filesystem = (plistlib.loads(subprocess.check_output(["diskutil", "info", "-plist", command("df", "-P", root).splitlines()[-1].split()[0]]))["FilesystemType"] if MAC
                  else command("findmnt", "-n", "-o", "FSTYPE", "-T", root))
    if filesystem != ("apfs" if MAC else "btrfs"):
        raise RuntimeError(f"Unexpected filesystem: {filesystem}")
    start = time.perf_counter_ns()
    generator = random.Random(812)
    order = random.Random(1943)
    copy_first = {}
    for language in versions:
        schedule = [True] * (pairs // 2) + [False] * (pairs // 2)
        if pairs % 2:
            schedule.append(order.choice([True, False]))
        order.shuffle(schedule)
        copy_first[language] = schedule
    fixture = root / "source"
    fixture.mkdir()
    sources = []
    for index, size in enumerate([4096] * 24 + [262144] * 24 + [4194304] * 8):
        path = fixture / f"file-{index:03}"
        with path.open("wb") as output:
            output.write(generator.randbytes(size))
            os.fchmod(output.fileno(), 0o750 if index % 3 == 0 else 0o640)
            stamp = 1700000000000000000 + index * 1000000000
            os.utime(output.fileno(), ns=(stamp, stamp))
            os.fsync(output.fileno())
        sources.append(path)
    expected = [signature(path) for path in sources]
    prep = time.perf_counter_ns() - start
    logical = sum(item[1] for item in expected)
    trials = []
    for pair in range(pairs):
        languages = list(versions)
        order.shuffle(languages)
        for language in languages:
            for method in (("copy", "clone") if copy_first[language][pair] else ("clone", "copy")):
                dest = Path(tempfile.mkdtemp(dir=root, prefix="dest-"))
                targets = [dest / source.name for source in sources]
                # Hashing immediately before each trial verifies the source and warms its data.
                if [signature(path) for path in sources] != expected:
                    raise RuntimeError("Source changed")
                paths = [path for files in zip(sources, targets) for path in files]
                trial = measure([root / language, method, *paths])
                actual = [signature(path) for path in targets]
                if actual != expected:
                    raise RuntimeError(f"{language} {method} failed destination verification")
                sharing = None
                if not MAC:
                    try:
                        lines = command("btrfs", "filesystem", "du", "--raw", *targets).splitlines()[1:]
                        columns = [list(map(int, line.split(maxsplit=3)[:3])) for line in lines]
                        if len(columns) != len(targets):
                            raise RuntimeError("Missing Btrfs extent rows")
                        sharing = sum(total - exclusive for total, exclusive, _ in columns)
                    except subprocess.CalledProcessError:
                        pass
                # Mutate every destination and verify the source outside timing.
                for source, target in zip(sources, targets):
                    if source.samefile(target):
                        raise RuntimeError("Source and destination are the same inode")
                    with source.open("rb") as original, target.open("r+b") as output:
                        output.write(bytes([original.read(1)[0] ^ 255]))
                if [signature(path) for path in sources] != expected:
                    raise RuntimeError("Destination modification changed source")
                trials.append(dict(trial, pair=pair + 1, language=language, method=method,
                                   logical_bytes=logical, verified_files=len(targets), isolation_verified_files=len(targets),
                                   shared_extent_bytes=sharing))
                shutil.rmtree(dest)
    return {
        "benchmark": "Warm-source per-file kernel filesystem microbenchmark",
        "platform": platform.system(), "kernel": platform.release(),
        "architecture": platform.machine(), "filesystem": filesystem,
        "run_started": run_started, "load_average_before": load_before, "load_average_after": os.getloadavg(),
        "toolchains": versions, "unavailable_toolchains": ["swift"] if "swift" not in versions else [],
        "fixture_preparation_wall_ns": prep, "files": len(sources),
        "fixture_sha256": hashlib.sha256("".join(item[0] for item in expected).encode()).hexdigest(),
        "notes": [
            "Independent language implementations. Randomized language order per round and balanced, randomized copy-first/clone-first order per language.",
            "Clone uses clonefile or FICLONE. Stock baseline uses explicit buffered read/write. Both preserve regular-file mode and mtime and call fsync per file.",
            "Verification checks SHA-256, sizes, mode, mtime, uid/gid, Linux xattr names, and destination write isolation. Fixture contains only regular files without custom xattrs.",
            "Fixture preparation includes random generation, writes, fsync and hashing. No cache drops. Timings start at process launch and include exit.",
            "Process byte counters are OS accounting, not device totals or persistence proof. POSIX fsync on macOS is not F_FULLFSYNC.",
            "Shared extent bytes use Btrfs referenced minus exclusive data from filesystem du, not compressed media size. APFS sharing and attributable device totals are unavailable.",
        ],
        "trials": trials,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home())
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--linux-swift", action="store_true", help="Compare Swift instead of Go on Linux")
    args = parser.parse_args()
    if args.pairs < 2:
        parser.error("--pairs must be at least 2")
    with tempfile.TemporaryDirectory(prefix="strata-language-", dir=args.root.resolve()) as root:
        print(json.dumps(run(Path(root), args.pairs, args.linux_swift), indent=2))
