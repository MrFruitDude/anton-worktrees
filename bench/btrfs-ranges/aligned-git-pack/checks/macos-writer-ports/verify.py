#!/usr/bin/env python3
"""Verify native Mac refusal of both Linux Btrfs materialization modes."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("writer", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    writer = args.writer.resolve(strict=True)
    observations = []
    with tempfile.TemporaryDirectory(prefix="apfs-flag-rejection-") as folder:
        scratch = Path(folder)
        payload = scratch / "blob"
        payload.write_bytes(b"private Btrfs flag refusal control\n" * 4096)
        oid = subprocess.check_output(["git", "hash-object", payload], text=True).strip()
        manifest = scratch / "inputs.tsv"
        manifest.write_text(f"{oid}\t{payload}\n")
        for flags in (
            ("--clone-layout",),
            ("--pack-readback",),
            ("--bind-map", "--clone-layout", "--pack-readback", "--delta-base"),
        ):
            result_path = scratch / "rejected.pack"
            before = sorted(p.name for p in scratch.iterdir())
            completed = subprocess.run([writer, *flags, result_path, manifest], capture_output=True)
            assert completed.returncode != 0
            assert completed.stdout == b""
            error = completed.stderr.decode().strip()
            assert error == "Error: --clone-layout and --pack-readback require Linux Btrfs"
            assert not result_path.exists()
            after = sorted(p.name for p in scratch.iterdir())
            assert after == before
            observations.append(dict(flags=flags, exit_code=completed.returncode, stderr=error,
                                     stdout_bytes=len(completed.stdout), output_exists=False,
                                     scratch_entries_before=before, scratch_entries_after=after))
    args.output.write_text(json.dumps(observations, indent=2) + "\n")


if __name__ == "__main__":
    main()
