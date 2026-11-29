"""Compare directory captures in disposable, matched Linux processes."""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import resource
import statistics
import struct
import subprocess
import tempfile
import time


ORDER = ("released", "rust", "rust", "released")


def command(*args):
    return subprocess.check_output(args, text=True, timeout=75).strip()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def synthetic(root, depth):
    rng = random.Random(108)
    a = rng.randbytes(1024)
    b = a[:512] + rng.randbytes(512)
    c = rng.randbytes(512) + b[512:]
    roots = [root / f"tree-{n:02}" for n in range(2)]
    files = {"a-root": a, "b-donor": b, "compressed": b"cargo fixture symbols\n" * 2048,
             "independent": rng.randbytes(4096), "empty": b""}
    if depth == 2:
        files["c-second-hop"] = c
    for tree in roots:
        tree.mkdir(parents=True)
        for name, data in files.items():
            (tree / name).write_bytes(data)
        for i in range(12):
            (tree / f"repeat-{i:02}").write_bytes(a if i % 2 else files["compressed"])
    return roots


def holdout(release, archive, root):
    roots = [root / f"tree-{n:02}" for n in range(2)]
    inventory = [json.loads(line) for line in command(release, "list", archive).splitlines()]
    for ordinal, tree in enumerate(roots):
        candidates = [row for row in inventory if row["path"].startswith(tree.name + "/")
                      and row["path"].endswith(".rlib")]
        allowance = (8 if ordinal == 0 else 16) << 20
        added = 0
        for row in sorted(candidates, key=lambda rec: (rec["bytes"], rec["path"])):
            if row["bytes"] > allowance:
                continue
            name = row["path"]
            relative = Path(name).relative_to(tree.name)
            assert all(part not in ("..", ".") for part in relative.parts)
            target = tree / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            command(release, "extract", archive, name, target)
            assert (target.stat().st_size, sha(target)) == (row["bytes"], row["sha256"])
            allowance -= row["bytes"]
            added += 1
        assert added
    return roots


def inventory(roots):
    return {f"tree-{index:02}/{path.relative_to(root)}": (path.stat().st_size, sha(path))
            for index, root in enumerate(roots) for path in sorted(root.rglob("*"))
            if path.is_file()}


def timing(binary, archive, roots):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.perf_counter()
    packed = json.loads(command(binary, "create", archive, *roots))
    wall = time.perf_counter() - started
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = after.ru_utime - before.ru_utime + after.ru_stime - before.ru_stime
    result = dict(wall_s=wall, cpu_s=cpu, bytes=archive.stat().st_size, sha256=sha(archive),
                  pack_s=packed["pack_s"])
    assert packed["bytes"] == result["bytes"]
    return result


def shape(path):
    data = path.read_bytes()
    offset, dictionary, magic = struct.unpack("<QQ8s", data[-24:])
    index = json.loads(data[offset:-24])
    depths = []
    raw, independent_frames = 0, 0
    for i, chunk in enumerate(index["chunks"]):
        base = chunk.get("b")
        if base is None:
            raw += chunk["raw"] == chunk["stored"]
            independent_frames += chunk["raw"] != chunk["stored"]
            depths.append(0)
        else:
            assert base < i and chunk["raw"] > chunk["stored"]
            depths.append(depths[base] + 1)
    assert max(depths) <= 2
    assert (magic == b"ANTLAB05") == (2 in depths)
    assert dictionary == 0
    histogram = collections.Counter(depths)
    return dict(format=magic.decode(), dictionary_bytes=dictionary, stored_raw=raw,
                independent_frames=independent_frames, donor_one_hop=histogram[1],
                donor_two_hop=histogram[2], unique_recipes=len(index["recipes"]))


def verify(release, candidate, archive, expected, extraction):
    list_output = command(release, "list", archive)
    found = {row["path"]: (row["bytes"], row["sha256"])
             for row in map(json.loads, list_output.splitlines())}
    assert found == expected and len(list_output.splitlines()) == len(expected)
    check = command(release, "check", archive)
    assert json.loads(check)["files_verified"] == len(expected)
    assert command(candidate, "check", archive) == check
    for name, (size, digest) in found.items():
        command(release, "extract", archive, name, extraction)
        assert (extraction.stat().st_size, sha(extraction)) == (size, digest)
        extraction.unlink()
    return dict(released_extract_hashes_verified=len(found), both_checks=json.loads(check))


def work(args, root, roots, expected_depth=None):
    expected = inventory(roots)
    runs = {name: [] for name in set(ORDER)}
    outputs = {}
    for step, arm in enumerate(ORDER):
        archive = root / f"{arm}-{step}.anton"
        sample = timing(getattr(args, arm), archive, roots)
        if arm in outputs:
            assert sample["sha256"] == runs[arm][0]["sha256"]
            archive.unlink()
        else:
            outputs[arm] = archive
        runs[arm].append(sample)
    assert inventory(roots) == expected
    results = {}
    for arm, trials in runs.items():
        info = shape(outputs[arm])
        assert info["stored_raw"] and info["independent_frames"]
        if arm == "rust" and expected_depth is not None:
            assert info["donor_one_hop"]
            assert bool(info["donor_two_hop"]) == (expected_depth == 2)
        results[arm] = {
            "samples": trials,
            "median_wall_s": statistics.median(x["wall_s"] for x in trials),
            "median_cpu_s": statistics.median(x["cpu_s"] for x in trials),
            **info,
            **verify(args.released, args.rust, outputs[arm], expected, root / "one-extract"),
        }
    return dict(files=len(expected), logical_bytes=sum(x[0] for x in expected.values()), arms=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("released", "rust", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--holdout", type=Path, help="Optional archive with two trees of .rlib files")
    parser.add_argument("--cpu", type=int)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists")
    if args.cpu is not None:
        os.sched_setaffinity(0, {args.cpu})
    with tempfile.TemporaryDirectory(prefix="arwe-") as tmp:
        root = Path(tmp)
        result = dict(kernel=platform.release(), codec="zstandard 0.1.9", cpu=args.cpu, order=ORDER,
                      release=command(args.released, "--version"), release_binary_sha256=sha(args.released),
                      codec_binary_sha256=sha(args.rust),
                      encoder_level=12, fixtures={})
        for depth in (1, 2):
            folder = root / f"synthetic-{depth}"
            result["fixtures"][f"synthetic_depth_{depth}"] = work(args, folder,
                                                                  synthetic(folder, depth), depth)
        if args.holdout is not None:
            result["holdout_source_sha256"] = sha(args.holdout)
            folder = root / "cargo-holdout"
            result["fixtures"]["cargo_holdout"] = work(args, folder,
                                                       holdout(args.released, args.holdout, folder))
    result["scratch_removed"] = not root.exists()
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
