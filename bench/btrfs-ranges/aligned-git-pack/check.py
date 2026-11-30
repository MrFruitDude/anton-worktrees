"""Check Git compatibility, raw offsets and failed publication of the research writer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import zlib


def run(program, *args, cwd=None, check=True):
    return subprocess.run([str(program), *map(str, args)], cwd=cwd, check=check,
                          capture_output=True)


def verify(writer, temp):
    repo = temp / "repo"
    run("git", "init", "-q", "--object-format=sha1", repo)
    rng = random.Random(1950)
    sizes = (0, 1, 15, 16, 31, 4095, 4096, 4097, 61439, 61440, 61441,
             65535, 65536, 122880, 129017, 3 * 1024 * 1024 + 11)
    contents = {}
    paths = {}
    manifest = temp / "blobs.tsv"
    for n in sizes:
        data = rng.randbytes(n)
        path = temp / f"fixture {n}"
        path.write_bytes(data)
        oid = run("git", "hash-object", path).stdout.strip().decode()
        contents[oid] = data
        paths[oid] = path
    manifest.write_text("".join(f"{oid}\t{path}\n" for oid, path in paths.items()))
    output = temp / "first.pack"
    result = run(writer, output, manifest)
    pack = output.read_bytes()
    lines = [line.split("\t") for line in result.stdout.decode().splitlines()]
    shared = dict.fromkeys(contents, 0)
    for oid, position, offset, length in lines:
        position, offset, length = map(int, (position, offset, length))
        assert shared[oid] == offset
        assert position % 4096 == offset % 4096 == length % 4096 == 0 and length > 0
        assert pack[position:position + length] == contents[oid][offset:offset + length]
        shared[oid] += length
    assert all(covered == len(contents[oid]) // 4096 * 4096 for oid, covered in shared.items())
    assert pack[:12] == b"PACK" + (2).to_bytes(4, "big") + len(sizes).to_bytes(4, "big")
    assert hashlib.sha1(pack[:-20]).digest() == pack[-20:]
    # Parse every zlib stream independently of Git, including empty and short objects.
    cursor = 12
    for data in contents.values():
        first = pack[cursor]
        assert first >> 4 & 7 == 3
        size, shift, byte = first & 15, 4, first
        cursor += 1
        while byte & 128:
            byte = pack[cursor]
            cursor += 1
            size |= (byte & 127) << shift
            shift += 7
        assert size == len(data)
        stream = zlib.decompressobj()
        assert stream.decompress(pack[cursor:]) == data and stream.eof
        cursor = len(pack) - len(stream.unused_data)
    assert cursor == len(pack) - 20

    with output.open("rb") as inp:
        subprocess.run(["git", "index-pack", "--strict", "--stdin"], cwd=repo,
                       stdin=inp, capture_output=True, check=True)
    for oid, data in contents.items():
        assert run("git", "cat-file", "blob", oid, cwd=repo).stdout == data
    run("git", "fsck", "--full", cwd=repo)
    second = temp / "repeat.pack"
    assert run(writer, second, manifest).stdout == result.stdout and second.read_bytes() == pack
    reject = run(writer, second, manifest, check=False)
    assert reject.returncode and not reject.stdout and second.read_bytes() == pack
    # A stale manifest must fail after streaming and keep the name available for retry.
    path = paths[next(reversed(paths))]
    with path.open("r+b") as f:
        f.seek(-1, os.SEEK_END)
        final_byte = f.read(1)
        f.seek(-1, os.SEEK_END)
        f.write(bytes([final_byte[0] ^ 128]))
    target = temp / "retry.pack"
    reject = run(writer, target, manifest, check=False)
    assert reject.returncode and not reject.stdout and not target.exists()
    with path.open("r+b") as f:
        f.seek(-1, os.SEEK_END)
        f.write(final_byte)
    assert run(writer, target, manifest).stdout == result.stdout
    bad = temp / "bad.tsv"
    bad.write_text(manifest.read_text() * 2)
    reject = run(writer, temp / "duplicate.pack", bad, check=False)
    assert reject.returncode and not reject.stdout and not (temp / "duplicate.pack").exists()
    return {"git": run("git", "--version").stdout.decode().strip(), "sizes": sizes,
            "file_bytes": sum(sizes), "pack_bytes": len(pack), "span_count": len(lines),
            "aligned_bytes": sum(shared.values()), "pack_sha256": hashlib.sha256(pack).hexdigest(),
            "validated": ["git index-pack --strict", "git fsck --full", "all blob OIDs and bytes",
                          "independent zlib decode", "span alignment, bytes and coverage",
                          "deterministic output", "no overwrite", "digest mismatch rollback",
                          "duplicate rejection", "retry"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("writer", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(verify(args.writer.resolve(), Path(tmp)), indent=2))
