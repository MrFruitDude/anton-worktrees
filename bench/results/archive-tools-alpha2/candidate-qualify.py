"""Check release candidates on a pinned Cargo archive or public synthetic fixtures."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile
import time

LINUX_FIXTURE_SHA = "07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853"
RELEASED_LINUX_BIN_SHA = "c4bfd454ba4dad956badf8a859c8a690ee23ef173c4a4cdb094b2c2b8f2d0343"


def stream(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NOATIME", 0)), "rb")


def sha(path):
    digest = hashlib.sha256()
    with stream(path) as file:
        while True:
            payload = file.read(1 << 20)
            if not payload:
                return digest.hexdigest()
            digest.update(payload)


def warm(path):
    with stream(path) as file:
        while file.read(1 << 20):
            pass


def timed(arm, command, helper, reference):
    if helper:
        prefix = [helper]
    else:
        prefix = ["/usr/bin/time", "-l"]
    start = time.monotonic()
    result = subprocess.run([*prefix, *command], check=True, capture_output=True, text=True)
    wall = time.monotonic() - start
    assert result.stdout == reference
    if helper:
        observation = json.loads(result.stderr)
    else:
        user, system = re.search(r"([\d.]+) user\s+([\d.]+) sys", result.stderr).groups()
        rss = int(re.search(r"(\d+)\s+maximum resident set size", result.stderr).group(1))
        read_ops = int(re.search(r"(\d+)\s+block input operations", result.stderr).group(1))
        observation = dict(user_s=float(user), system_s=float(system),
                           peak_rss_kib=rss // 1024, block_input_operations=read_ops)
    return dict(arm=arm, wall_s=wall, cpu_s=observation["user_s"] + observation["system_s"],
                **observation)


def pair(path, binaries, order, helper, reference):
    warm(path)
    return [timed(arm, [binaries[arm], "check", path, *(["--cache"] if arm == "cache" else [])],
                  helper, reference) for arm in order]


def reject_corrupt(path, binaries, offset, scratch):
    corrupted = scratch / "corrupt.anton"
    data = bytearray(path.read_bytes())
    data[offset] ^= 1
    corrupted.write_bytes(data)
    observed = {}
    for arm, binary in binaries.items():
        result = subprocess.run([binary, "check", corrupted, *(["--cache"] if arm == "cache" else [])],
                                capture_output=True, text=True)
        assert result.returncode == 1 and not result.stdout and "checksum mismatch" in result.stderr
        observed[arm] = "checksum mismatch"
    return observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("released", "candidate", "reference", "linux-helper", "result"):
        parser.add_argument("--" + option, type=Path)
    parser.add_argument("--cpu", type=int)
    args = parser.parse_args()
    assert args.released and args.candidate and args.reference and args.result
    assert not args.result.exists()
    if args.cpu is not None:
        os.sched_setaffinity(0, {args.cpu})

    binaries = dict(alpha1=args.released, ordinary=args.candidate, cache=args.candidate)
    versions = {name: subprocess.check_output([binary, "--version"], text=True).strip()
                for name, binary in binaries.items() if name != "cache"}
    assert versions == dict(alpha1="anton-archive 0.1.0-alpha.1", ordinary="anton-archive 0.1.0-alpha.2")
    digests = {name: sha(name_path) for name, name_path in binaries.items() if name != "cache"}
    if args.linux_helper:
        assert digests["alpha1"] == RELEASED_LINUX_BIN_SHA
        fixtures = [("cargo", args.reference, LINUX_FIXTURE_SHA, 1480, 415, None)]
    else:
        fixtures = [
            (name, args.reference.parent / f"public-{name}.anton", row["archive_sha256"],
             row["files_verified"], row["recipes_verified"], row["corruption_offset"])
            for name, row in json.loads(args.reference.read_bytes()).items()
        ]
    result = dict(
        platform=platform.system(), machine=platform.machine(), kernel=platform.release(),
        versions=versions, binary_sha256=digests, pinned_cpu=args.cpu,
        cases={},
    )
    for name, path, digest, files, recipes, corruption in fixtures:
        assert sha(path) == digest
        reference = subprocess.check_output([args.released, "check", path], text=True)
        assert json.loads(reference) == dict(files_verified=files, recipes_verified=recipes)
        observation = dict(
            archive_sha256=digest, archive_bytes=path.stat().st_size, expected=json.loads(reference),
            default_vs_alpha1=[pair(path, binaries, order, args.linux_helper, reference)
                               for order in (("alpha1", "ordinary"), ("ordinary", "alpha1"))],
            cache_vs_default=[pair(path, binaries, order, args.linux_helper, reference)
                              for order in (("ordinary", "cache"), ("cache", "ordinary"))],
        )
        if corruption is not None:
            with tempfile.TemporaryDirectory(prefix="anton-corrupt-", dir=args.result.parent) as tmp:
                observation["rejected_corruption"] = reject_corrupt(path, binaries, corruption, Path(tmp))
        assert sha(path) == digest
        result["cases"][name] = observation
    with args.result.open("x") as out:
        json.dump(result, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
