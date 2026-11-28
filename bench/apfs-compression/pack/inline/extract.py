"""Extract previously compressed small blobs from a pinned public SHA-1 pack fixture."""
import argparse
import binascii
from collections import Counter
from contextlib import contextmanager
import gzip
import hashlib
import json
from pathlib import Path
import struct
import time
import zlib


def export(repo, manifest, output, timings=None):
    stage_cpu, stage_wall = Counter(), Counter()
    whole_cpu, whole_wall = time.process_time(), time.perf_counter()

    @contextmanager
    def stage(name):
        cpu, wall = time.process_time(), time.perf_counter()
        yield
        stage_cpu[name] += time.process_time() - cpu
        stage_wall[name] += time.perf_counter() - wall

    with stage("fixture_manifest"):
        meta = json.loads(gzip.decompress(manifest.read_bytes()))["integrity"]["tracked_content_hashes"][0]
        names = {name: row for name, row in meta.items() if name.startswith("apps/server/src/") and name.endswith(".ts")}
        wanted = {bytes.fromhex(row["index_oid"]): row["sha256"] for row in names.values()}
    stats = Counter(paths=len(names), unique_blobs=len(wanted))
    done = set()
    with output.open("xb") as dest:
        for path in sorted((repo / "objects/pack").glob("*.idx")):
            with stage("pack_index_and_lookup"):
                idx = path.read_bytes()
                assert idx[:8] == bytes.fromhex("ff744f6300000002")
                total, = struct.unpack_from(">I", idx, 1028)
                start = 1032
                offsets = struct.unpack_from(f">{total}I", idx, start + 24 * total)
                assert max(offsets) < 1 << 31, "this fixture uses small packs"
                pack = path.with_suffix(".pack")
                end = pack.stat().st_size - 20
                ordered = sorted(offsets)
                following = dict(zip(ordered, ordered[1:] + [end]))
                selected = []
                for i, off in enumerate(offsets):
                    oid = idx[start + 20*i:start + 20*(i+1)]
                    if oid in wanted and oid not in done:
                        selected.append((i, off, oid))
            with pack.open("rb") as stream:
                for i, off, oid in selected:
                    done.add(oid)
                    with stage("pack_read_crc_and_header"):
                        stream.seek(off)
                        entry = stream.read(following[off] - off)
                        assert binascii.crc32(entry) == struct.unpack_from(">I", idx, start + 20*total + 4*i)[0]
                        if entry[0] >> 4 & 7 != 3:
                            stats["delta_blobs"] += 1
                            continue
                        j = 0
                        length = entry[0] & 15
                        shift = 4
                        while entry[j] & 128:
                            j += 1
                            length |= (entry[j] & 127) << shift
                            shift += 7
                        packed = entry[j + 1:]
                    category = "inline" if len(packed) + 16 <= 3802 else "larger"
                    with stage(f"verify_{category}_zlib_sha256_git_oid"):
                        decoder = zlib.decompressobj()
                        data = decoder.decompress(packed) + decoder.flush()
                        assert decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
                        assert len(data) == length and hashlib.sha256(data).hexdigest() == wanted[oid]
                        assert hashlib.sha1(b"blob %d\0" % length + data).digest() == oid
                    stats["full_blobs"] += 1
                    stats["full_blob_bytes"] += length
                    if len(packed) + 16 > 3802:
                        stats["exceeds_inline"] += 1
                        continue
                    stats["inline_blobs"] += 1
                    stats["inline_packed_bytes"] += len(packed)
                    stats["inline_logical_bytes"] += length
                    with stage("fixture_bundle_write"):
                        dest.write(oid + bytes.fromhex(wanted[oid]) + struct.pack("<II", length, len(packed)) + packed)
    assert done == set(wanted)
    if timings:
        result = {name: {"cpu_ms": 1000 * stage_cpu[name], "wall_ms": 1000 * stage_wall[name]}
                  for name in stage_cpu}
        result["total"] = {"cpu_ms": 1000 * (time.process_time() - whole_cpu),
                           "wall_ms": 1000 * (time.perf_counter() - whole_wall)}
        timings.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("repo", "manifest", "output"):
        p.add_argument("--" + opt, required=True, type=Path)
    p.add_argument("--timings", type=Path)
    export(**vars(p.parse_args()))
