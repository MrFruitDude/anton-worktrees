"""Count potential aligned block reuse in the verified public Git corpus."""
import argparse
from collections import defaultdict
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


def measure(manifest, repo):
    size = 4096
    with gzip.open(manifest, "rt") as raw:
        record = json.load(raw)
    by_path = defaultdict(set)
    expected = {}
    observations = defaultdict(int)
    for checkout in record["integrity"]["tracked_content_hashes"]:
        for path, entry in checkout.items():
            oid = entry["index_oid"]
            assert oid == entry["git_oid_observed"]
            assert expected.setdefault(oid, entry["sha256"]) == entry["sha256"]
            by_path[path].add(oid)
            observations[oid] += 1

    blobs = {}
    logical_bytes = 0
    # A file-backed request avoids a full stdin pipe blocking a full output pipe.
    with tempfile.TemporaryFile() as requests:
        requests.write("".join(oid + "\n" for oid in sorted(expected)).encode())
        requests.seek(0)
        with subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"],
                              env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
                              stdin=requests, stdout=subprocess.PIPE) as git:
            for oid in sorted(expected):
                reply = git.stdout.readline().split()
                if len(reply) != 3 or reply[:2] != [oid.encode(), b"blob"]:
                    raise ValueError(f"Missing local blob {oid}")
                length = int(reply[2])
                data = git.stdout.read(length)
                assert len(data) == length and git.stdout.read(1) == b"\n"
                assert hashlib.sha256(data).hexdigest() == expected[oid]
                logical_bytes += length * observations[oid]
                blobs[oid] = [hashlib.sha256(data[start:start + size]).digest()
                              for start in range(0, length, size)]
            assert git.stdout.read(1) == b"" and git.wait() == 0

    same_path_blobs = same_path_blocks = 0
    opportunities = []
    for path, oids in by_path.items():
        whole = sum(len(blobs[oid]) for oid in oids)
        blocks = len({(i, digest) for oid in oids for i, digest in enumerate(blobs[oid])})
        same_path_blobs += whole
        same_path_blocks += blocks
        if whole > blocks:
            opportunities.append(dict(path=path, versions=len(oids), reusable_bytes=(whole - blocks) * size))
    actual = record["allocation"]["before"]["tracked_detail"]["tracked_logical_bytes_in_all_checkouts"]
    assert logical_bytes == actual
    return dict(commit=record["source"]["fixed_revision"], worktrees=len(record["integrity"]["tracked_content_hashes"]),
                distinct_blobs=len(blobs), logical_bytes=logical_bytes, block_size=size,
                model="One full block per distinct tail, including short files. No inline data, holes, compression, metadata or block placement costs.",
                independent_bytes=size * sum(len(blobs[oid]) * count for oid, count in observations.items()),
                same_path_identical_files_bytes=size * same_path_blobs,
                same_path_same_offset_blocks_bytes=size * same_path_blocks,
                any_path_any_offset_blocks_bytes=size * len({d for pages in blobs.values() for d in pages}),
                paths_with_cross_revision_block_reuse=len(opportunities),
                largest_same_path_opportunities=sorted(opportunities, key=lambda r: -r["reusable_bytes"])[:10])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=Path(__file__).parent /
                        "results/t3-source-corpus-linux-btrfs-sparse-aware.json.gz")
    args = parser.parse_args()
    print(json.dumps(measure(args.manifest, args.repo), indent=2))
