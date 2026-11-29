"""Verify both archives against a local inventory and compare exact payload prefixes."""
import argparse
import hashlib
import json
from pathlib import Path
import resource
import struct
import subprocess
import time


def digest(path, limit=None):
    with path.open("rb") as file:
        h = hashlib.sha256()
        while limit != 0:
            data = file.read((1 << 20) if limit is None else min(limit, 1 << 20))
            if not data:
                assert limit is None
                break
            h.update(data)
            if limit is not None:
                limit -= len(data)
        return h.hexdigest()


def layout(path, version):
    size = 24 if version == 3 else 32
    with path.open("rb") as file:
        file.seek(-size, 2)
        offset, dictionary = struct.unpack("<QQ", file.read(16))
    return {"prefix_bytes": offset, "dictionary_bytes": dictionary,
            "archive_bytes": path.stat().st_size, "index_bytes": path.stat().st_size - size - offset}


def verify(binary, archive, inventory):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    stdout = subprocess.check_output([binary, "verify", archive, inventory], text=True, timeout=300)
    elapsed = time.monotonic() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(json.loads(stdout), wall_s=elapsed,
                cpu_s=after.ru_utime - before.ru_utime + after.ru_stime - before.ru_stime,
                cumulative_peak_child_rss=after.ru_maxrss)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("binary", "v3", "v4", "inventory", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    a = parser.parse_args()
    ra, rb = layout(a.v3, 3), layout(a.v4, 4)
    assert ra["prefix_bytes"] == rb["prefix_bytes"] and ra["dictionary_bytes"] == rb["dictionary_bytes"]
    start_sha = digest(a.v3)
    prefix = digest(a.v3, ra["prefix_bytes"])
    assert prefix == digest(a.v4, rb["prefix_bytes"])
    a_verify = verify(a.binary, a.v3, a.inventory)
    b_verify = verify(a.binary, a.v4, a.inventory)
    assert a_verify["files_verified"] == b_verify["files_verified"]
    assert a_verify["reads_verified"] == b_verify["reads_verified"] == 1024
    assert digest(a.v3) == start_sha
    evidence = {"state": "complete", "prefix_sha256": prefix, "source_unchanged": True,
                "inventory_sha256": digest(a.inventory),
                "v3": dict(ra, archive_sha256=start_sha, verify=a_verify),
                "v4": dict(rb, archive_sha256=digest(a.v4), verify=b_verify)}
    a.output.write_text(json.dumps(evidence, indent=2) + "\n")
