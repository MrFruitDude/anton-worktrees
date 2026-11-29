"""Compare process-level warm integrity checks without modifying any source archives."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import tempfile
import time


BASE_SHA = "07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853"


def source(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME | os.O_NOFOLLOW), "rb")


def sha(path):
    with source(path) as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def archive_index(path):
    with source(path) as file:
        file.seek(-24, os.SEEK_END)
        offset, _, magic = struct.unpack("<QQ8s", file.read(24))
        assert magic == b"ANTLAB05"
        file.seek(offset)
        return json.loads(file.read(path.stat().st_size - 24 - offset))


def invocation(binary, operation, archive, operands=()):
    start = time.monotonic()
    child = subprocess.Popen([binary, operation, archive, *operands],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
    io = {key: int(val) for key, val in
          (line.split(": ") for line in Path(f"/proc/{child.pid}/io").read_text().splitlines())}
    _, status, resources = os.wait4(child.pid, 0)
    child.returncode = os.waitstatus_to_exitcode(status)
    stdout, stderr = child.communicate()
    return dict(
        wall_s=time.monotonic() - start,
        cpu_s=resources.ru_utime + resources.ru_stime,
        user_s=resources.ru_utime,
        system_s=resources.ru_stime,
        io=io,
        status=child.returncode,
    ), stdout, stderr


def check(binary, archive, expected):
    metrics, stdout, stderr = invocation(binary, "check", archive)
    assert metrics["status"] == 0, stderr
    assert json.loads(stdout) == expected
    return metrics, stdout


def warm(archive):
    with source(archive) as file:
        while file.read(1 << 20):
            pass


def pair(archive, binaries, baseline, candidate, expected, ordinal):
    order = (baseline, candidate) if ordinal % 2 == 0 else (candidate, baseline)
    warm(archive)
    arms = {}
    reference = None
    for arm in order:
        arms[arm], stdout = check(binaries[arm], archive, expected)
        if reference is None:
            reference = stdout
        else:
            assert stdout == reference
    return dict(order=order, metrics=arms)


def demand(index, recipes):
    direct = Counter(block for recipe in recipes for block in index["recipes"][recipe])
    total = direct.copy()
    for block in reversed(range(len(index["chunks"]))):
        row = index["chunks"][block]
        if "b" in row and total[block]:
            total[row["b"]] += total[block]
    chunks = index["chunks"]
    details = dict(
        distinct_blocks=len(total),
        requests=sum(total.values()),
        repeats=sum(total.values()) - len(total),
        compressed_payload_bytes=sum(chunks[block]["stored"] * count
                                     for (block, count) in total.items()),
        zstd_calls=sum(count for (block, count) in total.items()
                       if chunks[block]["stored"] < chunks[block]["raw"]),
    )
    return direct, total, details


def checksums(index):
    return dict(files_verified=len(index["items"]),
                recipes_verified=len({item["recipe"] for item in index["items"]}))


def disjoint_archive(path):
    rng = random.Random(0xB2388)
    blocks, recipes, items = [], [], []
    extent = 8192
    with path.open("xb") as out:
        for file_id in range(32):
            recipe = []
            digest = hashlib.sha256()
            for _ in range(512):
                payload = rng.randbytes(extent)
                blocks.append(dict(offset=out.tell(), stored=extent, raw=extent))
                recipe.append(len(blocks) - 1)
                out.write(payload)
                digest.update(payload)
            recipes.append(recipe)
            items.append(dict(path=f"tree-00/file-{file_id:02}", recipe=file_id,
                              bytes=len(recipe) * extent, sha256=digest.hexdigest()))
        index_offset = out.tell()
        out.write(json.dumps(dict(chunks=blocks, recipes=recipes, items=items)).encode())
        out.write(struct.pack("<QQ8s", index_offset, 0, b"ANTLAB05"))


def corrupt(temporary, archive, block, details, binaries):
    dest = temporary / "corrupt.anton"
    with source(archive) as inp, dest.open("xb") as out:
        shutil.copyfileobj(inp, out, 1 << 20)
    with dest.open("r+b") as file:
        file.seek(details["offset"] + details["stored"] // 2)
        changed = bytes((file.read(1)[0] ^ 0x01,))
        file.seek(-1, os.SEEK_CUR)
        file.write(changed)
    outcomes = {}
    for arm in ("released", "cache24"):
        metrics, stdout, stderr = invocation(binaries[arm], "check", dest)
        assert metrics["status"] != 0 and not stdout and stderr
        outcomes[arm] = dict(exit=metrics["status"], success_output=False,
                             checksum_error=b"checksum mismatch" in stderr)
    dest.unlink()
    return dict(chunk=block, stored=details["stored"], raw=details["raw"], outcomes=outcomes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("archive", "holdout", "released", "same-toolchain", "cache8", "cache24", "scratch", "result"):
        parser.add_argument(f"--{arg}", required=True, type=Path)
    parser.add_argument("--cpu", type=int, required=True)
    args = parser.parse_args()
    os.sched_setaffinity(0, {args.cpu})
    assert sha(args.archive) == BASE_SHA and not args.result.exists()
    archive_identity = args.archive.stat()
    binaries = {key: getattr(args, key.replace("-", "_")) for key in
                ("released", "same-toolchain", "cache8", "cache24")}
    index = archive_index(args.archive)
    expected = checksums(index)
    assert expected == dict(files_verified=1480, recipes_verified=415)
    recipes = dict.fromkeys(item["recipe"] for item in index["items"])
    _, total, profile_check = demand(index, recipes)
    selected = max(index["items"], key=lambda row: row["bytes"])
    _, _, profile_extract = demand(index, [selected["recipe"]])
    result = dict(
        kernel=os.uname().release, pinned_cpu=args.cpu,
        archives=dict(primary_sha256=BASE_SHA, holdout_sha256=sha(args.holdout)),
        binary_sha256={key: sha(binary) for key, binary in binaries.items()},
        primary_expected=expected,
        static_decode_profile=dict(check=profile_check, largest_entry_extract=profile_extract),
    )

    result["cap_screening"] = [
        pair(args.archive, binaries, "cache8", "cache24", expected, n) for n in range(2)
    ]
    result["primary"] = [
        pair(args.archive, binaries, "released", "cache24", expected, n) for n in range(4)
    ]
    result["same_toolchain_control"] = [
        pair(args.archive, binaries, "same-toolchain", "cache24", expected, n) for n in range(2)
    ]
    holdout_expected = checksums(archive_index(args.holdout))
    result["holdout_expected"] = holdout_expected
    result["holdout"] = [
        pair(args.holdout, binaries, "released", "cache24", holdout_expected, n) for n in range(4)
    ]
    with tempfile.TemporaryDirectory(prefix="check-cache-", dir=args.scratch) as temporary:
        temporary = Path(temporary)
        disjoint = temporary / "distinct.anton"
        disjoint_archive(disjoint)
        disjoint_expected = dict(files_verified=32, recipes_verified=32)
        result["disjoint_expected"] = disjoint_expected
        result["disjoint_archive_sha256"] = sha(disjoint)
        result["disjoint"] = [
            pair(disjoint, binaries, "same-toolchain", "cache24", disjoint_expected, n) for n in range(4)
        ]

        chunks = index["chunks"]
        donors = {chunk["b"] for chunk in chunks if "b" in chunk}
        shared = max((block for block in donors if chunks[block]["stored"] == chunks[block]["raw"]),
                     key=lambda block: total[block])
        unique = next(block for (block, count) in total.items()
                      if count == 1 and chunks[block]["stored"] == chunks[block]["raw"])
        result["corruption"] = {
            label: corrupt(temporary, args.archive, block, chunks[block], binaries)
            for label, block in (("shared_donor", shared), ("one_recipe", unique))
        }

        result["extract_unchanged"] = {}
        for arm in ("released", "cache24"):
            output = temporary / f"{arm}.extract"
            metrics, stdout, stderr = invocation(
                binaries[arm], "extract", args.archive, (selected["path"], output))
            assert metrics["status"] == 0 and not stdout and not stderr
            assert (output.stat().st_size, sha(output)) == (selected["bytes"], selected["sha256"])
            result["extract_unchanged"][arm] = metrics
        result["extract_verified_bytes"] = selected["bytes"]
    assert sha(args.archive) == BASE_SHA
    new_identity = args.archive.stat()
    assert (new_identity.st_atime_ns, new_identity.st_mtime_ns, new_identity.st_ctime_ns) == (
        archive_identity.st_atime_ns, archive_identity.st_mtime_ns, archive_identity.st_ctime_ns)
    with args.result.open("x") as outfile:
        json.dump(result, outfile, indent=2)
        outfile.write("\n")


if __name__ == "__main__":
    main()
