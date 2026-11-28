#!/usr/bin/env python3
"""Read-only inventory of native Cargo deps outputs in one Git worktree family."""
import argparse
from collections import defaultdict
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path
import resource
import shutil
import stat
import struct
import subprocess
import time

READ_FLAGS = os.O_RDONLY | os.O_NOATIME | os.O_NOFOLLOW | os.O_NONBLOCK
BUF_SIZE = 256
MAP_FLAGS = 0x1 | 0x8 | 0x2000  # last, encoded, shared


def key(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def discover(repo):
    output = subprocess.check_output(["git", "-C", repo, "worktree", "list", "--porcelain", "-z"])
    roots = [Path(os.fsdecode(record[9:])) for record in output.split(b"\0") if record.startswith(b"worktree ")]
    by_inode, directories, path_bytes, paths = {}, 0, 0, 0
    device = repo.stat().st_dev
    for index, root in enumerate(roots):
        for profile in ("debug", "release"):
            base = root / "target" / profile / "deps"
            if any(part.is_symlink() for part in (base, base.parent, base.parent.parent)):
                continue
            try:
                fd = os.open(base, READ_FLAGS | os.O_DIRECTORY)
            except (FileNotFoundError, NotADirectoryError):
                continue
            directories += 1
            try:
                with os.scandir(fd) as entries:
                    for entry in entries:
                        if not entry.name.endswith((".rlib", ".rmeta")):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if not stat.S_ISREG(st.st_mode) or not st.st_size:
                            continue
                        paths += 1
                        path_bytes += st.st_size
                        if st.st_dev != device:
                            raise RuntimeError("the inventory requires one filesystem device")
                        token = key(st)
                        record = by_inode.setdefault(token[:2], dict(
                            path=base / entry.name, token=token, aliases=[], roots=set(),
                            relative_aliases=[],
                            size=st.st_size, allocated=st.st_blocks * 512, links=st.st_nlink,
                        ))
                        if record["token"] != token:
                            raise RuntimeError("target changed during inventory; rerun with idle builds")
                        record["aliases"].append((index, entry.name))
                        record["relative_aliases"].append((index, profile, entry.name))
                        record["roots"].add(index)
            finally:
                os.close(fd)
    corpus = dict(registered_worktrees=len(roots), deps_directories=directories,
                  worktrees_with_artifacts=len(set().union(*(row["roots"] for row in by_inode.values()))),
                  artifact_paths=paths, path_logical_bytes=path_bytes, distinct_inodes=len(by_inode),
                  inode_logical_bytes=sum(row["size"] for row in by_inode.values()),
                  inode_st_blocks_bytes=sum(row["allocated"] for row in by_inode.values()),
                  hardlink_aliases_removed=paths-len(by_inode),
                  hardlink_logical_bytes_removed=path_bytes - sum(row["size"] for row in by_inode.values()))
    return by_inode, corpus


def candidates(records, by_name):
    groups = defaultdict(set)
    for identity, row in records.items():
        names = {name for _, name in row["aliases"]}
        for name in names if by_name else (None,):
            groups[name, row["size"]].add(identity)
    return [
        ids for _, ids in sorted(groups.items())
        if len(ids) >= 2 and len(set.union(*(records[i]["roots"] for i in ids))) >= 2
    ]


def open_record(row):
    fd = os.open(row["path"], READ_FLAGS)
    if key(os.fstat(fd)) != row["token"]:
        os.close(fd)
        raise RuntimeError("target changed since inventory; rerun with idle builds")
    return os.fdopen(fd, "rb")


def meter():
    usage = resource.getrusage(resource.RUSAGE_SELF)
    io = {name.rstrip(":"): int(value) for name, value in
          (line.split() for line in Path("/proc/self/io").read_text().splitlines())}
    return time.perf_counter(), usage.ru_utime + usage.ru_stime, io["read_bytes"]


def measure(records, groups):
    started = meter()
    ids = sorted(set().union(*groups))
    digests = {}
    for identity in ids:
        row = records[identity]
        with open_record(row) as stream:
            digests[identity] = hashlib.file_digest(stream, "sha256").digest()
            assert key(os.fstat(stream.fileno())) == row["token"]
    elapsed, cpu, block_read = (round(end - start, 6) for start, end in zip(started, meter()))
    return digests, dict(groups=len(groups), pair_slots=sum(len(group)*(len(group)-1)//2 for group in groups),
                         hash_inputs=len(ids), hash_logical_bytes=sum(
        records[i]["size"] for i in ids
    ), wall_seconds=elapsed, process_cpu_seconds=cpu, process_storage_read_bytes=block_read)


def equal_classes(records, groups, digests):
    classes = set()
    for group in groups:
        by_hash = defaultdict(set)
        for identity in group:
            by_hash[digests[identity]].add(identity)
        for ids in by_hash.values():
            if len(ids) >= 2 and len(set.union(*(records[i]["roots"] for i in ids))) >= 2:
                classes.add(frozenset(ids))
    # Hardlinks with alternate names can connect two otherwise separate groups.
    merged = []
    for ids in sorted(classes, key=lambda ids: sorted(ids)):
        touching, untouching = [], []
        for existing in merged:
            (touching if existing & ids else untouching).append(existing)
        merged = untouching + [ids.union(*touching)]
    return merged


def mapping(row):
    request = bytearray(32 + 56 * BUF_SIZE)
    struct.pack_into("=QQIIII", request, 0, 0, (1 << 64) - 1, 0, 0, BUF_SIZE, 0)
    with open_record(row) as stream:
        try:
            fcntl.ioctl(stream.fileno(), 0xc020660b, request)
        except OSError:
            return None
        assert key(os.fstat(stream.fileno())) == row["token"]
    count, = struct.unpack_from("=I", request, 20)
    if not 0 < count <= BUF_SIZE:
        return None
    cursor, parts, flags_seen = 0, [], 0
    for index in range(count):
        logical, physical, size, flags = struct.unpack_from("=QQQ16xI", request, 32 + index * 56)
        if logical != cursor or not (physical and size) or flags & ~MAP_FLAGS:
            return None
        cursor += size
        parts.append((logical, physical, size))
        flags_seen |= flags
    if not flags & 1 or cursor < row["size"]:
        return None
    return tuple(parts), flags_seen


def union_bytes(intervals):
    total, end = 0, 0
    for start, finish in sorted(intervals):
        total += max(0, finish-max(start, end))
        end = max(end, finish)
    return total


def summarize(records, classes, maps):
    result = defaultdict(int)
    for ids in classes:
        size = records[min(ids)]["size"]
        result["duplicate_content_groups"] += 1
        result["exact_duplicate_inodes_beyond_one"] += len(ids)-1
        result["exact_duplicate_logical_bytes_beyond_one"] += (len(ids)-1)*size
        known = [maps[i][0] for i in ids if maps[i] is not None]
        result["identically_mapped_logical_bytes_beyond_one"] += (len(known)-len(set(known)))*size
        result["additional_logical_bytes_upper_bound"] += max(0, len(ids)-1-len(known)+len(set(known)))*size
        result["different_complete_map_logical_bytes"] += max(0, len(set(known))-1)*size
        result["duplicate_inodes_without_usable_map"] += len(ids)-len(known)
        if all(maps[i] is not None and not maps[i][1] & 8 for i in ids):
            extents = [maps[i][0] for i in ids]
            physical = union_bytes((offset, offset+length) for parts in extents for _, offset, length in parts)
            donor = min(sum(length for _, _, length in parts) for parts in extents)
            result["plain_complete_duplicate_group_physical_bytes"] += physical
            result["plain_complete_duplicate_group_non_donor_physical_bytes"] += physical-donor
    return dict(result)


def adapter_scope(records):
    """Screen the exact relative artifacts accepted by the experiment."""
    paths = defaultdict(set)
    for identity, record in records.items():
        for _, profile, name in record["relative_aliases"]:
            paths[(profile, name, record["size"])].add(identity)

    def span(ids):
        return len(ids) >= 2 and len(set.union(*(records[i]["roots"] for i in ids))) >= 2

    def totals(ids):
        return {"files": len(ids), "logical_bytes": sum(records[i]["size"] for i in ids)}

    groups = [ids for ids in paths.values() if span(ids)]
    digests, screening = measure(records, groups)
    classes = equal_classes(records, groups, digests)
    participants = set().union(*classes)
    single_link = {i for i, record in records.items() if record["links"] == 1}
    size_bound = {i for i, record in records.items() if 64 << 10 <= record["size"] <= 4 << 20}
    eligible = single_link & size_bound
    eligible_groups = [ids & eligible for ids in groups if span(ids & eligible)]
    eligible_classes = equal_classes(records, eligible_groups, digests)
    eligible_participants = set().union(*eligible_classes)
    maps = {i: mapping(records[i]) for i in participants}

    return dict(
        candidate_key="same profile, relative artifact basename, size",
        min_artifact_bytes=64 << 10, max_artifact_bytes=4 << 20,
        all_scoped=totals(records), all_with_multiple_hardlinks=totals(records.keys() - single_link),
        all_eligible_before_duplicate_filter=totals(eligible),
        duplicate_participants=totals(participants),
        duplicate_participants_with_multiple_hardlinks=totals(participants - single_link),
        duplicate_participants_outside_size_bound=totals(participants - size_bound),
        eligible_duplicate_participants=totals(eligible_participants),
        screening=screening,
        path_and_content_equal=summarize(records, classes, maps),
        eligible_path_and_content_equal=summarize(records, eligible_classes, maps),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("--sample-dir", type=Path, help="existing empty disposable directory for one verified pair")
    parser.add_argument("--adapter-scope", action="store_true", help="report the experimental adapter's narrower coverage")
    args = parser.parse_args()
    started = meter()
    records, corpus = discover(args.repo)
    if args.adapter_scope:
        print(json.dumps(dict(corpus=corpus, **adapter_scope(records)), indent=2))
        return
    named, size_only = candidates(records, True), candidates(records, False)
    corpus["inventory_and_candidate_cpu_seconds"] = round(meter()[1]-started[1], 6)
    runs, digests = [], {}
    for block, order in enumerate((("basename_size", "size_only"), ("size_only", "basename_size")), 1):
        for label, groups in ((label, named if label == "basename_size" else size_only) for label in order):
            values, stats = measure(records, groups)
            assert digests.setdefault(label, values) == values
            runs.append(dict(block=block, route=label, **stats))
    classes = {label: equal_classes(records, groups, digests[label])
               for label, groups in (("basename_size", named), ("size_only", size_only))}
    maps_started = meter()
    maps = {identity: mapping(row) for identity, row in records.items()}
    types = defaultdict(lambda: dict(files=0, logical_bytes=0, st_blocks_bytes=0))
    for identity, row in records.items():
        label = "unavailable" if maps[identity] is None else "encoded_present" if maps[identity][1] & 8 else "plain"
        bucket = types[label]
        bucket["files"] += 1
        bucket["logical_bytes"] += row["size"]
        bucket["st_blocks_bytes"] += row["allocated"]
    plain_physical = union_bytes(
        (offset, offset+length) for identity, info in maps.items() if info is not None and not info[1] & 8
        for _, offset, length in info[0]
    )
    mapped_seconds, mapped_cpu, mapped_read = (round(end - start, 6) for start, end in zip(maps_started, meter()))
    footprint = dict(corpus=corpus, fiemap_classes=types, plain_files_distinct_physical_bytes=plain_physical,
                     fiemap_wall_seconds=mapped_seconds, fiemap_cpu_seconds=mapped_cpu,
                     fiemap_process_storage_read_bytes=mapped_read, screening=runs,
                     equality={label: summarize(records, groups, maps) for label, groups in classes.items()})
    if args.sample_dir:
        assert args.sample_dir.is_dir() and not any(args.sample_dir.iterdir())
        sample = next((i, j) for group in classes["basename_size"] for i, j in itertools.combinations(sorted(group), 2)
                      if records[i]["path"].suffix == records[j]["path"].suffix == ".rlib"
                      and 1_048_576 <= records[i]["size"] <= 8_388_608
                      and maps[i] is not None and maps[j] is not None and maps[i][0] != maps[j][0])
        for label, identity in zip(("a.rlib", "b.rlib"), sample):
            row = records[identity]
            with open_record(row) as source, (args.sample_dir / label).open("xb") as dest:
                shutil.copyfileobj(source, dest)
                assert key(os.fstat(source.fileno())) == row["token"]
        assert (args.sample_dir / "a.rlib").read_bytes() == (args.sample_dir / "b.rlib").read_bytes()
        footprint["exact_byte_comparison_sample"] = dict(
            artifact_class="rlib", size=records[sample[0]]["size"],
            sha256=digests["basename_size"][sample[0]].hex(), independent_observed_maps=True,
        )
    print(json.dumps(footprint, indent=2))


if __name__ == "__main__":
    main()
