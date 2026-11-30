"""Verify native pack readback, source races, and explicit fallback behavior."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clone-layout"))
from check import cap, layout, run


def source_race(writer, root):
    source = root / "race.asset"
    size = 32 << 20
    data = random.Random(77).randbytes(size)
    source.write_bytes(data)
    manifest = root / "race.manifest"
    oid = hashlib.sha1(f"blob {size}\0".encode() + data).hexdigest()
    manifest.write_text(f"{oid}\t{source}\n")
    output = root / "race-output"
    output.mkdir()
    pack = output / "raced.pack"
    with subprocess.Popen([writer, "--bind-map", "--pack-readback", pack, manifest],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        deadline = time.monotonic() + 15
        observed_size = None
        while process.poll() is None and time.monotonic() < deadline:
            for partial in output.glob(".tmp*"):
                try:
                    staged = partial.stat().st_size
                except FileNotFoundError:
                    continue
                if 2 * cap.PAGE <= staged <= size // 2:
                    observed_size = staged
                    break
            if observed_size is not None:
                break
            time.sleep(.001)
        if observed_size is None:
            process.kill()
            process.communicate()
            raise RuntimeError("did not observe a private pack before cloning the final page")
        with source.open("r+b") as stream:
            stream.seek(size - cap.PAGE)
            stream.write(bytes([data[-cap.PAGE] ^ 1]))
            stream.flush()
        stdout, stderr = process.communicate(timeout=30)
    assert process.returncode != 0 and b"blob OID mismatch" in stderr, stderr
    assert not stdout and not pack.exists() and not list(output.iterdir())
    return dict(source_bytes=size, observed_private_pack_bytes=observed_size,
                edited_source_offset=size-cap.PAGE, reject="blob OID mismatch",
                no_published_pack_or_spans=True)


def fallback(writer, root, other_fs):
    source = other_fs / "foreign.dat"
    payload = random.Random(88).randbytes(2 * cap.PAGE)
    source.write_bytes(payload)
    oid = hashlib.sha1(f"blob {len(payload)}\0".encode() + payload).hexdigest()
    manifest = root / "foreign.manifest"
    manifest.write_text(f"{oid}\t{source}\n")
    output = root / "foreign.pack"
    assert not run(writer, "--pack-readback", output, manifest, success=False)
    assert not output.exists()
    assert not run(writer, "--pack-readback", other_fs / "foreign.pack", manifest, success=False)
    assert not (other_fs / "foreign.pack").exists()
    run(writer, output, manifest)
    repo = root / "fallback.git"
    run("git", "init", "--bare", "-q", "--object-format=sha1", repo)
    with output.open("rb") as stream:
        run("git", "-C", repo, "index-pack", "--strict", "--stdin", stdin=stream)
    assert run("git", "-C", repo, "cat-file", "blob", oid) == payload
    return dict(cross_device_clone_refused=True, non_btrfs_output_refused=True,
                buffered_mode_native_git_verified=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("writer", "reference", "scratch", "unsupported-scratch", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    writer = args.writer.resolve(strict=True)
    reference = args.reference.resolve(strict=True)
    assert run("findmnt", "-n", "-T", args.scratch, "-o", "FSTYPE").strip() == b"btrfs"
    assert run("findmnt", "-n", "-T", args.unsupported_scratch, "-o", "FSTYPE").strip() != b"btrfs"
    with (tempfile.TemporaryDirectory(prefix="pack-readback-", dir=args.scratch) as folder,
          tempfile.TemporaryDirectory(prefix="pack-readback-unsupported-", dir=args.unsupported_scratch) as foreign):
        root = Path(folder).resolve()
        run("chattr", "+m", root)
        shim = root / "writer"
        shim.write_text("#!/usr/bin/python3\nimport os, sys\n"
                        f"writer = {str(writer)!r}\n"
                        "args = ['--pack-readback' if a == '--clone-layout' else a for a in sys.argv[1:]]\n"
                        "os.execv(writer, [writer, *args])\n")
        shim.chmod(0o700)
        modes = layout(shim, reference, root, root)
        mutation = source_race(writer, root)
        fallbacks = fallback(writer, root, Path(foreign).resolve())
        result = dict(status="COMPLETE", method="Native filesystem tests; no I/O timing",
                      writer_sha256=cap.sha(writer), reference_sha256=cap.sha(reference),
                      kernel=os.uname().release, git=run("git", "--version").decode().strip(),
                      layouts=modes, concurrent_source_edit=mutation, fallbacks=fallbacks)
    with args.output.open("x") as report:
        json.dump(result, report, indent=2)
        report.write("\n")


if __name__ == "__main__":
    main()
