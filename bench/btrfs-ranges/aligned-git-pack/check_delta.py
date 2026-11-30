"""Check published objects and aligned spans, including multi-command Git deltas."""
import argparse
import hashlib
import json
from pathlib import Path
import random
import subprocess
import tempfile

from check import run


def verify(writer, root):
    sizes = (0, 1, 15, 127, 128, 4095, 4096, 4097, 61439, 61440, 61441, (1 << 24) + 65537)
    blobs = {}
    rand = random.Random(3550)
    for size in sizes:
        path = root / f"blob{size}"
        path.write_bytes(rand.randbytes(size))
        oid = run("git", "hash-object", path).stdout.strip().decode()
        blobs[oid] = path
    manifest = root / "inputs"
    manifest.write_text("".join(f"{oid}\t{path}\n" for oid, path in blobs.items()))
    pack = root / "proof.pack"
    rows = run(writer, "--delta-base", pack, manifest).stdout.decode().splitlines()
    repo = root / "verify.git"
    run("git", "init", "--bare", "-q", "--object-format=sha1", repo)
    with pack.open("rb") as inp:
        result = subprocess.run(["git", "index-pack", "--stdin", "--strict"], cwd=repo, stdin=inp,
                                capture_output=True, check=True)
    index = repo / "objects" / "pack" / f"pack-{result.stdout.decode().split()[-1]}.idx"
    verified = run("git", "verify-pack", "-v", index, cwd=repo).stdout.decode().splitlines()
    object_rows = {r.split()[0]: r.split() for r in verified if r.split()[1:2] == ["blob"]}
    assert len(object_rows) == 2 * len(sizes) - 1
    for oid, path in blobs.items():
        data = path.read_bytes()
        assert run("git", "cat-file", "blob", oid, cwd=repo).stdout == data
        row = object_rows[oid]
        if data:
            assert len(row) == 7 and row[5] == "1"
            helper = run("git", "cat-file", "blob", row[6], cwd=repo).stdout
            assert helper.startswith(data) and helper != data
    covered = dict.fromkeys(blobs, 0)
    with pack.open("rb") as source:
        for row in rows:
            oid, pos, offset, length = row.split("\t")
            pos, offset, length = map(int, (pos, offset, length))
            assert pos % 4096 == offset % 4096 == length % 4096 == 0
            assert covered[oid] == offset and length > 0
            with blobs[oid].open("rb") as target:
                source.seek(pos)
                target.seek(offset)
                assert source.read(length) == target.read(length)
            covered[oid] += length
    assert all(value == blobs[oid].stat().st_size // 4096 * 4096 for oid, value in covered.items())
    run("git", "fsck", "--full", cwd=repo)
    return dict(git=run("git", "--version").stdout.decode().strip(), sizes=sizes, objects=len(object_rows),
                verified_targets=len(blobs), verified_bases=len(object_rows)-len(blobs), spans=len(rows),
                span_bytes=sum(covered.values()), pack_sha256=hashlib.sha256(pack.read_bytes()).hexdigest())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("writer", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        print(json.dumps(verify(args.writer.resolve(), Path(scratch)), indent=2))
