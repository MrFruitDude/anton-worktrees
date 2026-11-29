"""Generate public synthetic archives with repeated V3 and V5 dictionary reads."""
import argparse
import ctypes
import ctypes.util
import hashlib
import json
from pathlib import Path
import struct

ROWS = 96
WIDTH = 64
BLOCK = 32 << 10


def generate(out, version, lib, ctx):
    data = bytearray()
    chunks, recipes, items = [], [], []

    def add(payload, base_id=None, dictionary=None):
        if dictionary is None:
            stored = payload
        else:
            candidate = ctypes.create_string_buffer(len(payload))
            size = lib.ZSTD_compress_usingDict(
                ctx, candidate, len(candidate), payload, len(payload),
                dictionary, len(dictionary), 3,
            )
            assert 0 < size < len(payload)
            stored = candidate.raw[:size]
        row = dict(offset=len(data), stored=len(stored), raw=len(payload))
        if base_id is not None:
            row["b"] = base_id
        data.extend(stored)
        chunk = len(chunks)
        chunks.append(row)
        return chunk

    def recipe(blocks, payloads):
        index = len(recipes)
        recipes.append(blocks)
        digest = hashlib.sha256(b"".join(payloads)).hexdigest()
        for alias in (0, 1):
            items.append(dict(path=f"tree-{alias:02}/synthetic-{index:03d}", recipe=index,
                              bytes=WIDTH * BLOCK, sha256=digest))

    roots = [hashlib.shake_256(f"anton public {i}".encode()).digest(BLOCK) for i in range(WIDTH)]
    root_ids = [add(block) for block in roots]
    recipe(root_ids, roots)
    intermediates = [b"base    " + block[8:] for block in roots]
    inter_ids = [add(payload, base_id, base) for payload, base_id, base
                 in zip(intermediates, root_ids, roots)] if version == 5 else []
    if version == 5:
        recipe(inter_ids, intermediates)

    for i in range(ROWS):
        ids, payloads = [], []
        for j, (root_id, root_payload) in enumerate(zip(root_ids, roots)):
            donor_id, donor = (inter_ids[j], intermediates[j]) if version == 5 and j % 2 else (
                root_id, root_payload)
            changed = donor[:12] + struct.pack("<II", i, j) + donor[20:]
            ids.append(add(changed, donor_id, donor))
            payloads.append(changed)
        recipe(ids, payloads)
    dictionary_bytes = 0
    index_offset = len(data)
    data.extend(json.dumps(dict(items=items, chunks=chunks, recipes=recipes),
                           separators=(",", ":")).encode())
    data.extend(struct.pack("<QQ8s", index_offset, dictionary_bytes,
                            f"ANTLAB0{version}".encode()))
    with out.open("xb") as file:
        file.write(data)
    return dict(archive_sha256=hashlib.sha256(data).hexdigest(), archive_bytes=len(data),
                files_verified=len(items), recipes_verified=len(recipes),
                corruption_offset=4096)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    lib = ctypes.CDLL(ctypes.util.find_library("zstd"))
    lib.ZSTD_createCCtx.restype = ctypes.c_void_p
    lib.ZSTD_freeCCtx.argtypes = [ctypes.c_void_p]
    lib.ZSTD_compress_usingDict.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p,
        ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int,
    ]
    lib.ZSTD_compress_usingDict.restype = ctypes.c_size_t
    ctx = lib.ZSTD_createCCtx()
    assert ctx
    try:
        fixtures = {f"v{v}": generate(args.out / f"public-v{v}.anton", v, lib, ctx)
                    for v in (3, 5)}
        (args.out / "fixtures.json").write_text(json.dumps(fixtures, indent=2) + "\n")
    finally:
        lib.ZSTD_freeCCtx(ctx)


if __name__ == "__main__":
    main()
