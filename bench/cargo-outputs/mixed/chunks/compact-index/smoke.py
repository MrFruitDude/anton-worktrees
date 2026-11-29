"""Small V3/V4 checks, malformed indexes, races and no-clobber."""
import concurrent.futures
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys


def run(binary, *args):
    return subprocess.check_output([binary, *args], timeout=30)


def reject(binary, *args, expected=None):
    p = subprocess.run([binary, *args], capture_output=True, timeout=30)
    assert p.returncode and not p.stdout, p
    error = p.stderr.decode().strip()
    if expected:
        assert expected in error, error
    return error


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    root = Path.cwd() / "source"
    root.mkdir()
    data = (b"artifact compile test\n" * 600 + hashlib.shake_256(b"compact-index-smoke").digest(98304))
    changed = bytearray(data)
    for offset in range(4001, len(changed), 8789):
        changed[offset] ^= 1
    files = {"fresh.bin": data, "edit.bin": bytes(changed), "empty.bin": b"", "equal.bin": data}
    for name, content in files.items():
        (root / name).write_bytes(content)
    inventory = {"groups": [{"root": str(root), "files": {
        name: {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        for name, content in files.items()
    }}]}
    manifest = Path("inventory.json")
    manifest.write_text(json.dumps(inventory))
    v3, v4 = Path("small.v3"), Path("small.v4")
    run(binary, "pack", manifest, v3, "fixed", "4096", "12", "0", "true")
    original = v3.read_bytes()
    info = json.loads(run(binary, "compact-index", v3, v4))
    compact = v4.read_bytes()
    assert len(compact) < len(original)
    offset, dictionary, decoded, magic = struct.unpack("<QQQ8s", compact[-32:])
    assert magic == b"ANTLAB04"
    assert original[:offset] == compact[:offset]
    assert decoded == len(original) - 24 - offset
    for archive in (v3, v4):
        verify = json.loads(run(binary, "verify", archive, manifest))
        assert verify["files_verified"] == len(files) and verify["reads_verified"] == 1024
        assert run(binary, "read", archive, "tree-00/fresh.bin", "4090", "35000") == data[4090:39090]
        assert not run(binary, "read", archive, "tree-00/empty.bin", "0", "0")
    compared = json.loads(run(binary, "compare-indexes", v3, v4, "4"))
    assert compared["reads_per_format"] == 1024 and compared["startup_runs_per_format"] == 4
    outcomes = {}
    old = Path("never-overwrite")
    old.write_bytes(b"known prior content")
    outcomes["prior_output"] = reject(binary, "compact-index", v3, old, expected="destination exists")
    assert old.read_bytes() == b"known prior content"
    bad = Path("bad.v4")
    commands = ("read", bad, "tree-00/fresh.bin", "0", "1")

    def test(name, new_bytes, diagnostic=None):
        bad.write_bytes(new_bytes)
        outcomes[name] = reject(binary, *commands, expected=diagnostic)

    test("truncated_trailer", compact[:-1], "invalid trailer")
    test("truncated_frame", compact[:-33] + compact[-32:], "invalid compressed index frame")
    test("declared_oversize", compact[:-32] + struct.pack("<QQQ8s", offset, dictionary, (32 << 20) + 1, magic),
         "invalid decoded index length")
    test("overexpansion", compact[:-32] + struct.pack("<QQQ8s", offset, dictionary, decoded - 1, magic),
         "compressed index size declaration mismatch")
    test("trailing_compressed_bytes", compact[:-32] + b"unexpected" + compact[-32:],
         "trailing compressed index bytes")
    data_error = bytearray(compact)
    data_error[-33] ^= 0x80
    test("invalid_index_checksum", data_error, "compressed index decode failed")
    with bad.open("wb") as stream:
        stream.seek((32 << 20) + 1)
        stream.write(struct.pack("<QQQ8s", 0, 0, 72, magic))
    outcomes["compressed_oversize"] = reject(binary, *commands, expected="invalid encoded index length")
    never = Path("rejected-output")
    outcomes["malformed_source"] = reject(binary, "compact-index", bad, never)
    assert not never.exists()

    shared = Path("race.v4")
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        results = list(pool.map(
            lambda _: subprocess.run([binary, "compact-index", v3, shared], capture_output=True, timeout=30), range(2)
        ))
    assert sorted(row.returncode for row in results) == [0, 1]
    assert shared.read_bytes() == compact and v3.read_bytes() == original
    assert all((root / name).read_bytes() == content for name, content in files.items())
    print(json.dumps({"state": "complete", "conversion": info, "failed_as_expected": outcomes,
                      "race_single_publish": True, "v3_unchanged": True, "source_unchanged": True}, indent=2))


if __name__ == "__main__":
    main()
