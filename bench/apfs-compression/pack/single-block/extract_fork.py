"""Export verified single-block APFS resource-fork candidates from packed Git blobs."""
import argparse
import binascii
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import struct
import zlib

PACK_HEADER = 60
RECORD = struct.Struct("<20s32sIIHH")  # oid, sha256, logical, zlib bytes, path bytes, mode
INLINE_MAX = 3802 - 16
BLOCK_MAX = 64 * 1024


def export(repo: Path, manifest: Path, output: Path):
    meta = json.loads(gzip.decompress(manifest.read_bytes()))["integrity"][
        "tracked_content_hashes"
    ][0]
    paths = {
        path: row
        for path, row in meta.items()
        if path.startswith("apps/server/src/") and path.endswith(".ts")
    }
    wanted = {bytes.fromhex(row["index_oid"]): (path, row) for path, row in paths.items()}
    stats = Counter(paths=len(paths), distinct_blobs=len(wanted))
    completed = set()
    with output.open("xb") as dest:
        for index_path in sorted((repo / "objects/pack").glob("*.idx")):
            index = index_path.read_bytes()
            assert index[:8] == bytes.fromhex("ff744f6300000002")
            count = struct.unpack_from(">I", index, 1028)[0]
            table = 1032
            offsets = struct.unpack_from(f">{count}I", index, table + 24 * count)
            assert max(offsets) < 1 << 31, "fixture uses 32-bit pack offsets"
            pack = index_path.with_suffix(".pack")
            pack_end = pack.stat().st_size - 20
            ordered = sorted(offsets)
            end_for = dict(zip(ordered, ordered[1:] + [pack_end]))
            with pack.open("rb") as source:
                for n, offset in enumerate(offsets):
                    oid = index[table + n * 20 : table + (n + 1) * 20]
                    if oid not in wanted or oid in completed:
                        continue
                    completed.add(oid)
                    source.seek(offset)
                    packed_entry = source.read(end_for[offset] - offset)
                    assert binascii.crc32(packed_entry) == struct.unpack_from(
                        ">I", index, table + 20 * count + 4 * n
                    )[0]
                    type_code = (packed_entry[0] >> 4) & 7
                    if type_code != 3:
                        stats["delta_objects"] += 1
                        continue
                    pos = 0
                    logical = packed_entry[0] & 15
                    shift = 4
                    while packed_entry[pos] & 0x80:
                        pos += 1
                        logical |= (packed_entry[pos] & 0x7f) << shift
                        shift += 7
                    pos += 1
                    compressed = packed_entry[pos:]
                    decoder = zlib.decompressobj()
                    plain = decoder.decompress(compressed) + decoder.flush()
                    path, row = wanted[oid]
                    assert decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
                    assert len(plain) == logical
                    assert hashlib.sha256(plain).hexdigest() == row["sha256"]
                    assert hashlib.sha1(b"blob %d\0" % logical + plain).digest() == oid
                    stats["full_objects"] += 1
                    stats["full_logical_bytes"] += logical
                    stats["full_packed_bytes"] += len(compressed)
                    if len(compressed) <= INLINE_MAX:
                        stats["within_inline"] += 1
                    else:
                        stats["over_inline"] += 1
                        if logical > BLOCK_MAX:
                            stats["over_one_block"] += 1
                        elif len(compressed) >= logical:
                            stats["not_smaller_than_plain"] += 1
                        else:
                            name = path.encode("utf-8")
                            mode = int(row["git_mode"], 8) & 0o777
                            dest.write(RECORD.pack(oid, bytes.fromhex(row["sha256"]),
                                                   logical, len(compressed), len(name), mode))
                            dest.write(name)
                            dest.write(compressed)
                            stats["resource_fork_candidates"] += 1
                            stats["candidate_logical_bytes"] += logical
                            stats["candidate_packed_bytes"] += len(compressed)
    assert completed == set(wanted), f"unseen objects: {len(set(wanted) - completed)}"
    stats["fixture_commit"] = "c48413adf9ccba9aace252012155bdc8e99b9e5a"
    stats["fixture_tree"] = "b9fd7825cf27b09c946322d8f54d52884813154b"
    stats["representation"] = "original Git zlib stream; no output-side inflate or recompress"
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    export(args.repo, args.manifest, args.output)
