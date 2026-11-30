"""Screen all large binary blobs in the pinned public T3 fixture."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from run import BUNDLE_SHA, PAGE, TREE, Ineligible, git_id, plan

COW = 16 * 1024
MINIMUM = 64 * 1024
BINARY_SUFFIXES = {".glb", ".woff", ".woff2", ".ttf", ".otf", ".wasm", ".png", ".jpg",
                   ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".icns", ".pdf", ".zip",
                   ".mp4", ".mp3", ".ogg", ".wav", ".bin", ".dat"}


def cow_estimate(data, writes, final_size):
    changed = {block for offset, chunk in writes if data[offset:offset + len(chunk)] != chunk
               for block in range(offset // COW, (offset + len(chunk) - 1) // COW + 1)}
    page_size = (final_size + PAGE - 1) // PAGE * PAGE
    return sum(min(COW, page_size - block * COW) for block in changed)


def screen(args):
    assert hashlib.sha256(args.bundle.read_bytes()).hexdigest() == BUNDLE_SHA
    assets = args.assets.resolve()
    assets.mkdir()
    records, selected = [], []
    with tempfile.TemporaryDirectory(dir=assets, prefix="binary-repo-") as folder:
        repo = Path(folder)
        def git(*argv, **kwargs):
            return subprocess.check_output([args.git, "-C", repo, *argv], **kwargs)
        git("clone", "-qb", "main", "--bare", str(args.bundle.resolve()), ".")
        assert git("rev-parse", "main^{tree}").decode().strip() == TREE
        candidates = {}
        for entry in git("ls-tree", "-lrz", "main").split(b"\0"):
            if not entry:
                continue
            fields, filename = entry.split(b"\t", 1)
            mode, kind, oid, size = fields.decode().split()
            if mode in {"100644", "100755"} and kind == "blob" and int(size) >= MINIMUM:
                candidates.setdefault(oid, []).append(filename.decode())
        for oid, paths in candidates.items():
            raw = git("cat-file", "blob", oid)
            media_suffix = any(Path(path).suffix.lower() in BINARY_SUFFIXES for path in paths)
            nul_prefix = b"\0" in raw[:8192]
            if not (media_suffix or nul_prefix):
                continue
            assert git_id(raw) == oid
            on_wire = len(git("pack-objects", "--stdout", "--no-reuse-object", "--no-reuse-delta",
                              input=(oid + "\n").encode()))
            record = dict(oid=oid, paths=paths, bytes=len(raw), stock_single_blob_pack_bytes=on_wire,
                          recognized_binary_suffix=media_suffix, nul_in_first_8192_bytes=nul_prefix)
            try:
                edits, unchanged, size = plan(raw)
            except Ineligible as reason:
                record.update(eligible=False, rejection=str(reason))
            else:
                private = cow_estimate(raw, edits, size)
                select = private + PAGE < on_wire
                record.update(eligible=True, logical_aligned_pack_bytes=size,
                              unchanged_logical_bytes=sum(length for _, length in unchanged),
                              estimated_private_pack_bytes=private,
                              estimated_incremental_index_bytes=PAGE, selected=select)
                if select:
                    name = oid + Path(paths[0]).suffix
                    (assets / name).write_bytes(raw)
                    selected.append(dict(name=name, source_path=paths[0], oid=oid, logical_bytes=len(raw),
                                         sha256=hashlib.sha256(raw).hexdigest()))
            records.append(record)
    (assets / "assets.json").write_text(json.dumps(selected, indent=2) + "\n")
    result = dict(git_tree=TREE, minimum_blob_bytes=MINIMUM, assumption="16 KiB touched CoW windows, 4 KiB per index",
                  large_unique_regular_blobs=len(candidates), binary_blobs=len(records),
                  eligible_blobs=sum(r["eligible"] for r in records), selected_for_native_pair=len(selected),
                  assets=records)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "assets", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--git", default="/usr/bin/git")
    screen(parser.parse_args())
