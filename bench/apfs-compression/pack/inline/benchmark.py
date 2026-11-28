"""Compare three ways to materialize the same verified files on private APFS images."""
import argparse
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import resource
import stat
import struct
import subprocess
import tarfile
import tempfile
import time
import zlib

HEADER = struct.Struct("<20s32sII")


def cmd(*args, env=None):
    return subprocess.run(args, capture_output=True, check=True, text=True, env=env, timeout=120).stdout


def measure(fn):
    def clock():
        c = resource.getrusage(resource.RUSAGE_CHILDREN)
        return time.perf_counter(), c.ru_utime + c.ru_stime + time.process_time()
    wall, cpu = clock()
    value = fn()
    end_wall, end_cpu = clock()
    return value, {"wall_ms": (end_wall - wall) * 1000, "cpu_ms": (end_cpu - cpu) * 1000}


def prepare(path, bundle):
    packed = bundle.read_bytes()
    verified = {}
    pos = 0
    while pos < len(packed):
        oid, digest, logical, comp = HEADER.unpack_from(packed, pos)
        begin = pos + HEADER.size
        pos = begin + comp
        assert 0 < comp <= 3786 and pos <= len(packed)
        decoder = zlib.decompressobj()
        data = decoder.decompress(packed[begin:pos]) + decoder.flush()
        assert decoder.eof and not decoder.unconsumed_tail and not decoder.unused_data
        assert len(data) == logical and hashlib.sha256(data).digest() == digest
        assert hashlib.sha1(f"blob {logical}\0".encode() + data).digest() == oid
        filename = oid.hex()
        assert filename not in verified
        verified[filename] = (data, digest)
    assert verified, "no eligible complete pack streams"
    return verified


def write_inputs(path, records):
    with (path / "plain.bin").open("xb") as plain, tarfile.open(path / "plain.tar", "w") as archive:
        for filename, (data, digest) in records.items():
            plain.write(HEADER.pack(bytes.fromhex(filename), digest, len(data), len(data)))
            plain.write(data)
            item = tarfile.TarInfo(filename)
            item.mode = 0o644
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))


def used(path):
    v = os.statvfs(path)
    return (v.f_blocks - v.f_bfree) * v.f_frsize


class Image:
    def __init__(self, folder):
        self.path = folder / "private.sparseimage"
        self.mount = folder / "mount"
        self.mount.mkdir()
        self.attached = False
        cmd("/usr/bin/hdiutil", "create", "-quiet", "-size", "512m", "-fs", "APFS",
            "-type", "SPARSE", self.path)

    def attach(self):
        cmd("/usr/sbin/diskutil", "image", "attach", "--nobrowse", "--mountOptions",
            "owners,noatime", "--mountPoint", self.mount, self.path)
        self.attached = True

    def detach(self):
        if self.attached:
            cmd("/usr/bin/hdiutil", "detach", "-quiet", self.mount)
            self.attached = False

    def settled(self):
        self.detach()
        self.attach()
        return used(self.mount)


def verify(path, records):
    assert {p.name for p in path.iterdir()} == records.keys()
    modes = set()
    compressed = blocks = 0
    for name, (data, digest) in records.items():
        f = path / name
        info = f.lstat()
        assert stat.S_ISREG(info.st_mode) and info.st_size == len(data) and info.st_nlink == 1
        assert hashlib.sha256(f.read_bytes()).digest() == digest
        modes.add(stat.S_IMODE(info.st_mode))
        compressed += bool(info.st_flags & 0x20)
        blocks += info.st_blocks * 512
    assert modes == {0o644}, modes
    return {"verified": len(records), "mode": "0644", "compressed_files": compressed,
            "file_reported_allocation_bytes": blocks}


def clone_edit(path, records):
    libc = ctypes.CDLL(None, use_errno=True)
    libc.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    names = list(records)
    witnessed = 0
    for i in sorted({0, len(names) // 2, len(names) - 1}):
        source = path / names[i]
        destination = path.parent / f"edit-{i}"
        if libc.clonefile(os.fsencode(source), os.fsencode(destination), 0):
            return {"samples": witnessed, "error": ctypes.get_errno()}
        expected, digest = records[source.name]
        try:
            assert destination.read_bytes() == expected
            assert destination.stat().st_ino != source.stat().st_ino
            updated = bytes([expected[0] ^ 1])
            with destination.open("r+b") as f:
                f.write(updated)
            assert destination.read_bytes() == updated + expected[1:]
            assert hashlib.sha256(source.read_bytes()).digest() == digest
            assert stat.S_IMODE(destination.stat().st_mode) == 0o644
            witnessed += 1
        finally:
            destination.unlink()
    return {"samples": witnessed, "error": None}


def git_fallback(root, input_dir, records):
    env = {"HOME": str(root), "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "LANG": "C"}
    repo, checkout = root / "fallback-repo", root / "fallback-worktree"
    cmd("/usr/bin/git", "init", "-qb", "main", repo, env=env)
    cmd("/usr/bin/tar", "-xpf", input_dir / "plain.tar", "-C", repo, env=env)
    git = ["/usr/bin/git", "-C", repo, "-c", "user.name=Fixture",
           "-c", "user.email=fixture@example.invalid"]
    cmd(*git, "add", ".", env=env)
    cmd(*git, "commit", "-qm", "Verified pack feasibility fallback", env=env)
    cmd(*git, "repack", "-ad", env=env)
    cmd(*git, "worktree", "add", "-q", "--detach", checkout, env=env)
    assert cmd("/usr/bin/git", "-C", checkout, "status", "--porcelain", env=env) == ""
    assert all(hashlib.sha256((checkout / key).read_bytes()).digest() == value[1]
               for key, value in records.items())
    return {"native_git_clean": True, "checksum_files": len(records)}


def main(args, path):
    os.umask(0o022)
    bundle_sha256 = hashlib.sha256(args.bundle.read_bytes()).hexdigest()
    if args.expect_bundle_sha256:
        assert bundle_sha256 == args.expect_bundle_sha256, "bundle differs from the pinned trial"
    records, verify_clock = measure(lambda: prepare(path, args.bundle))
    _, preparation = measure(lambda: write_inputs(path, records))
    result = {"bundle_sha256": bundle_sha256,
              "files": len(records), "logical_bytes": sum(len(data) for data, _ in records.values()),
              "verify_complete_zlib_sha256_git_oid": verify_clock,
              "prepare_controls_from_verified_buffers": preparation,
              "runs": []}

    def save():
        args.output.write_text(json.dumps(result, indent=2) + "\n")

    save()
    order = ("plain", "tar", "pack")
    for trial in range(args.triples):
        for arm in order if trial % 2 == 0 else order[::-1]:
            print(f"trial {trial + 1} {arm}", file=__import__("sys").stderr, flush=True)
            with tempfile.TemporaryDirectory(dir=path) as cell:
                image = Image(Path(cell))
                try:
                    image.attach()
                    root = image.mount
                    (root / ".metadata_never_index").touch()
                    (root / ".fseventsd").mkdir(exist_ok=True)
                    (root / ".fseventsd/no_log").touch()
                    destination = root / "tree"
                    destination.mkdir()
                    empty = image.settled()
                    if arm == "tar":
                        call = ["/usr/bin/tar", "--hfsCompression", "-xpf", path / "plain.tar",
                                "--no-same-owner", "-C", destination]
                    else:
                        bundle = args.bundle if arm == "pack" else path / "plain.bin"
                        call = [args.binary, arm, bundle, destination]
                    try:
                        materializer, elapsed = measure(lambda: cmd(*call))
                    except subprocess.CalledProcessError as error:
                        result["failure"] = {"arm": arm, "returncode": error.returncode,
                                             "stderr": error.stderr.strip()}
                        result["git_fallback"] = git_fallback(path, path, records)
                        save()
                        return
                    populated = image.settled()
                    checked, read = measure(lambda: verify(destination, records))
                    assert arm != "pack" or checked["compressed_files"] == len(records)
                    assert arm != "plain" or checked["compressed_files"] == 0
                    result["runs"].append({"trial": trial, "arm": arm,
                        "materialize": elapsed, "rust_stages": json.loads(materializer) if arm != "tar" else None,
                        "empty_apfs_used": empty, "populated_apfs_used": populated,
                        "retained_bytes_above_empty": populated - empty,
                        "read_and_checksum": read, "verification": checked,
                        "clone_then_edit": clone_edit(destination, records)})
                    save()
                finally:
                    image.detach()
    result["git_fallback"] = git_fallback(path, path, records)
    save()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle", default=Path("small.bin"), type=Path)
    p.add_argument("--binary", default=Path("materialize"), type=Path)
    p.add_argument("--output", default=Path("results.json"), type=Path)
    p.add_argument("--triples", default=4, type=int)
    p.add_argument("--expect-bundle-sha256", help="Require the exact measured input layout")
    args = p.parse_args()
    assert args.triples >= 2 and args.triples % 2 == 0
    args.bundle = args.bundle.resolve(strict=True)
    args.binary = args.binary.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=".") as directory:
        main(args, Path(directory).resolve())
