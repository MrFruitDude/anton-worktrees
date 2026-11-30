#!/usr/bin/env python3
"""Strict Git and same-offset controls for the Rust cloned-inode pack writer."""
import argparse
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
import zlib

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import capacity as cap

PAGE = 4096
STRIPE = 65536


def git(repo, *command, **kwargs):
    return subprocess.run(["git", "-C", repo, *command], check=True,
                          capture_output=True, **kwargs).stdout


def oid_for(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def create_file(path, data):
    with path.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def independently_decode(packed, data):
    assert packed[:12] == b"PACK" + struct.pack(">II", 2, 1)
    assert hashlib.sha1(packed[:-20]).digest() == packed[-20:]
    first = packed[12]
    assert first >> 4 & 7 == 3
    size = first & 15
    index = 12
    shift = 4
    while packed[index] & 128:
        index += 1
        size |= (packed[index] & 127) << shift
        shift += 7
    assert size == len(data)
    stream = zlib.decompressobj()
    assert stream.decompress(packed[index + 1:-20]) == data
    assert stream.eof and not stream.unused_data and not stream.unconsumed_tail


def verify(args, root, label, data, git_oid=None):
    oid = git_oid or oid_for(data)
    assert oid == oid_for(data)
    original = root / "source"
    packed = root / "result.pack"
    create_file(original, data)
    baseline = original.stat()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter_ns()
    result = subprocess.run([args.writer, packed, oid, original], capture_output=True)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_ms = ((after.ru_utime-before.ru_utime)+(after.ru_stime-before.ru_stime))*1000
    assert original.read_bytes() == data and original.stat().st_mtime_ns == baseline.st_mtime_ns
    if result.returncode == 2:
        assert not packed.exists() and not result.stdout
        assert not [p for p in root.iterdir() if p.name.startswith(".tmp")]
        return dict(label=label, blob_oid=oid, bytes=len(data), wall_ms=elapsed,
                    cpu_ms=cpu_ms, status="declined", reason=result.stderr.decode().strip())
    result.check_returncode()
    output = packed.read_bytes()
    independently_decode(output, data)
    receipts = []
    for raw in result.stdout.decode().splitlines():
        actual, left, right, size = raw.split("\t")
        a, b, n = map(int, (left, right, size))
        assert actual == oid and a == b and n > 0 and a%PAGE == n%PAGE == 0
        assert a%STRIPE == PAGE and a+n <= len(data) and data[a:a+n] == output[a:a+n]
        receipts.append((a, n))
    expected = [(offset+PAGE, (min(len(data)-offset, STRIPE)-PAGE)//PAGE*PAGE)
                for offset in range(0, len(data), STRIPE) if min(len(data)-offset,STRIPE) >= PAGE*2]
    assert receipts == expected and sum(n for _,n in receipts) > 0
    share_bytes = None
    if platform.system() == "Linux":
        source_map, pack_map = cap.maps(original), cap.maps(packed)
        for offset, size in receipts:
            assert (cap.mapped_pieces(source_map, offset, size)
                    == cap.mapped_pieces(pack_map, offset, size))
        share_bytes = sum(n for _,n in receipts)
    repo = root / "verify.git"
    repo.mkdir()
    git(repo, "init", "-q", "--bare", "--object-format=sha1")
    with packed.open("rb") as stream:
        git(repo, "index-pack", "--stdin", "--strict", stdin=stream)
    assert git(repo, "cat-file", "blob", oid) == data
    fsck = git(repo, "fsck", "--full").decode().splitlines()
    assert set(fsck) <= {f"dangling blob {oid}"}
    head, = (repo / "objects/pack").glob("pack-*.idx")
    rows = [line for line in git(repo, "verify-pack", "-v", head).decode().splitlines()
            if len(line.split()[0]) == 40]
    assert len(rows) == 1 and rows[0].split()[:3] == [oid, "blob", str(len(data))]
    assert not [p for p in root.iterdir() if p.name.startswith(".tmp")]
    return dict(label=label, blob_oid=oid, bytes=len(data), wall_ms=elapsed, cpu_ms=cpu_ms,
                status="published", pack_bytes=len(output), spans=len(receipts),
                aligned_bytes=sum(n for _,n in receipts), verified_physical_bytes=share_bytes,
                native_git_strict=True, independent_zlib=True, source_unchanged=True,
                pack_sha256=hashlib.sha256(output).hexdigest())


def controls(args, root):
    rng = random.Random(518)
    valid = b"A"*PAGE + rng.randbytes(STRIPE-PAGE) + b"Q"*PAGE + rng.randbytes(PAGE)
    input_file = root / "original"
    create_file(input_file, valid)
    oid = oid_for(valid)
    output = root / "output.pack"
    result = subprocess.run([args.writer, output, "0"*40, input_file], capture_output=True)
    assert result.returncode == 1 and b"does not match requested OID" in result.stderr
    assert not result.stdout and not output.exists() and input_file.read_bytes() == valid
    damaged = bytearray(valid)
    damaged[PAGE+1] ^= 1
    create_file(input_file, damaged)
    result = subprocess.run([args.writer, output, oid, input_file], capture_output=True)
    assert result.returncode == 1 and b"does not match requested OID" in result.stderr
    assert not result.stdout and not output.exists() and input_file.read_bytes() == damaged
    create_file(input_file, valid)
    output.write_bytes(b"keep existing bytes")
    result = subprocess.run([args.writer, output, oid, input_file], capture_output=True)
    assert result.returncode == 1 and not result.stdout and output.read_bytes() == b"keep existing bytes"
    output.unlink()
    output.symlink_to("missing")
    result = subprocess.run([args.writer, output, oid, input_file], capture_output=True)
    assert result.returncode == 1 and not result.stdout and os.readlink(output) == "missing"
    assert not [p for p in root.iterdir() if p.name.startswith(".tmp")]
    return ["incorrect_manifest_oid", "changed_source_against_original_oid",
            "existing_output_unchanged", "existing_dangling_symlink_unchanged",
            "private_stage_cleaned_on_all_errors"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("writer", "bundle", "scratch", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    args.writer = args.writer.resolve(strict=True)
    args.bundle = args.bundle.resolve(strict=True)
    assert cap.sha(args.bundle) == "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
    report = dict(status="RUNNING", os=platform.system(), kernel=platform.release(),
                  architecture=platform.machine(), writer_sha256=cap.sha(args.writer),
                  git=subprocess.check_output(["git","--version"],text=True).strip(), rows=[])
    with tempfile.TemporaryDirectory(prefix="same-offset-verify-", dir=args.scratch) as folder:
        root = Path(folder)
        if platform.system() == "Linux":
            assert subprocess.check_output(["findmnt","-no","FSTYPE","-T",root],text=True).strip()=="btrfs"
            subprocess.run(["chattr","+m",root],check=True)
        source = root / "bundle.git"
        git(root, "clone", "-q", "--bare", args.bundle, source)
        expected = json.loads((HERE.parent/"fs-compression/results.json").read_text())["runs"][0]["files"]
        for n,(oid,info) in enumerate(expected.items()):
            payload = git(source, "cat-file", "blob", oid)
            assert hashlib.sha256(payload).hexdigest()==info["sha256"]
            destination = root/f"public-{n}"
            destination.mkdir()
            report["rows"].append(verify(args, destination, info["source_path"], payload, oid))
        rng = random.Random(109)
        good = b"A"*PAGE + rng.randbytes(STRIPE-PAGE)
        for label,payload,desired in (
            ("smallest_eligible", b"A"*PAGE+rng.randbytes(PAGE), "published"),
            ("partial_stored_final", good+b"N"*PAGE+rng.randbytes(PAGE+53), "published"),
            ("exact_stripe_length", good*2, "published"),
            ("short_final_finish", good*2+b"tail text", "published"),
            ("compressible_page_final_finish", good+b"Q"*PAGE, "published"),
            ("no_untouched_page", b"A"*(PAGE*2-1), "declined"),
            ("random_first_header", rng.randbytes(STRIPE), "declined"),
            ("random_later_header", good+rng.randbytes(STRIPE), "declined"),
            ("random_final_header", good+rng.randbytes(PAGE), "declined"),
        ):
            case=root/label
            case.mkdir()
            row=verify(args,case,label,payload)
            assert row["status"]==desired, row
            report["rows"].append(row)
        reject = root/"reject"
        reject.mkdir()
        report["error_controls"] = controls(args,reject)
    report["status"]="COMPLETE"
    args.output.write_text(json.dumps(report,indent=2)+"\n")


if __name__=="__main__":
    main()
