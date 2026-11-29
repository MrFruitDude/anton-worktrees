"""Count same-path native Cargo outputs and optionally export a debug/release pair."""

import argparse
import json
import os
import shutil
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import inventory as inv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sample-dir", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    if args.sample_dir:
        args.sample_dir.mkdir(exist_ok=True)
        if any(args.sample_dir.iterdir()):
            parser.error("choose an empty sample directory")
    rows, census = inv.discover(args.repo.resolve())
    groups = defaultdict(set)
    for ident, row in rows.items():
        if row["links"] == 1 and (64 << 10) <= row["size"] <= (256 << 20):
            for _, profile, name in row["relative_aliases"]:
                groups[profile, name, row["size"]].add(ident)
    groups = {
        k: v
        for k, v in groups.items()
        if len(set().union(*(rows[i]["roots"] for i in v))) > 1
    }
    hashes, cost = inv.measure(rows, list(groups.values()))
    counts = {
        group: {"groups": 0, "additional_inodes": 0, "duplicate_logical_bytes": 0}
        for group in ("small", "large")
    }
    samples = []
    eligible = []
    for (profile, name, size), ids in groups.items():
        by_digest = defaultdict(list)
        for i in ids:
            by_digest[hashes[i]].append(i)
        for digest, members in by_digest.items():
            if len(set().union(*(rows[i]["roots"] for i in members))) < 2:
                continue
            count = counts["large" if size > 4 << 20 else "small"]
            count["groups"] += 1
            count["additional_inodes"] += len(members) - 1
            count["duplicate_logical_bytes"] += (len(members) - 1) * size
            if (4 << 20) < size <= (32 << 20):
                eligible.append(
                    (profile, Path(name).suffix, size, name, digest, members)
                )
    if args.sample_dir:
        for profile in ("debug", "release"):
            for ext in (".rlib", ".rmeta"):
                candidates = [r for r in eligible if r[:2] == (profile, ext)]
                if not candidates:
                    parser.error(f"no eligible matching {profile} {ext} sample")
                profile, ext, size, name, digest, ids = max(
                    candidates, key=lambda r: (r[2], r[3], r[4])
                )
                destination = args.sample_dir / profile / name
                destination.parent.mkdir(exist_ok=True)
                row = rows[min(ids)]
                with inv.open_record(row) as src, destination.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                    assert inv.key(os.fstat(src.fileno())) == row["token"]
                samples.append(
                    {
                        "profile": profile,
                        "name": name,
                        "size": size,
                        "sha256": digest.hex(),
                        "equal_inodes": len(ids),
                    }
                )
    args.output.write_text(
        json.dumps(
            {
                "census": census,
                "screening": cost,
                "estimates": counts,
                "samples": samples,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
