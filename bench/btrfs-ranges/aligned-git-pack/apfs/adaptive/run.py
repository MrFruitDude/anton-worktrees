"""Screen a 4–16 KiB same-offset pack prefix policy on pinned public T3 blobs."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import binary_screen as binary
import run as fixed

PREFIXES = tuple(k * fixed.PAGE for k in (1, 2, 3, 4))


def plan(data):
    if not data:
        raise fixed.Ineligible("empty asset")
    digest = hashlib.sha1()
    edits, unchanged = [], []
    header = fixed.PACK_HEADER + fixed.object_header(len(data)) + b"\x78\xda"
    for position in range(0, len(data), fixed.STRIPE):
        stripe = data[position:position + fixed.STRIPE]
        last = position + len(stripe) == len(data)
        for limit in PREFIXES:
            if len(stripe) <= limit:
                patch = header + fixed.deflate(stripe, True)
                if limit != fixed.PAGE and len(patch) > limit:
                    continue
                remainder = b""
                break
            packed = header + fixed.deflate(stripe[:limit], False)
            gap = limit - len(packed) - 5
            if gap < 0:
                continue
            try:
                pad = fixed.padding(gap)
            except fixed.Ineligible:
                continue
            remainder = stripe[limit:]
            patch = packed + pad + struct.pack("<BHH", int(last), len(remainder), 0xffff ^ len(remainder))
            assert len(patch) == limit
            break
        else:
            raise fixed.Ineligible(f"stripe at {position} has no fitting prefix up to 16 KiB")
        edits.append((position, patch))
        digest.update(patch)
        digest.update(remainder)
        if remainder:
            unchanged.append((position + len(patch), len(remainder)))
        ending = position + len(patch) + len(remainder)
        header = b""
    checksum = struct.pack(">I", zlib.adler32(data))
    digest.update(checksum)
    edits.append((ending, checksum + digest.digest()))
    return edits, unchanged, ending + 24


def evaluate(writer, data):
    begin = time.perf_counter_ns()
    try:
        result = writer(data)
    except fixed.Ineligible as error:
        return dict(eligible=False, reason=str(error), plan_ns=time.perf_counter_ns() - begin)
    elapsed = time.perf_counter_ns() - begin
    changes, unchanged, size = result
    return dict(eligible=True, plan_ns=elapsed, logical_pack_bytes=size,
                pack_sha1=changes[-1][1][-20:].hex(),
                unchanged_logical_bytes=sum(length for _, length in unchanged),
                prefix_stripes=dict(sorted(Counter(offset % fixed.STRIPE for offset, _ in unchanged).items())),
                private_pack_bytes_estimate=binary.cow_estimate(data, changes, size))


def screen(args):
    started = time.perf_counter_ns()
    assert hashlib.sha256(args.bundle.read_bytes()).hexdigest() == fixed.BUNDLE_SHA
    output = args.assets.resolve()
    output.mkdir()
    rows, parts = [], []
    with tempfile.TemporaryDirectory(prefix="adaptive-screen-", dir=output) as folder:
        repo = Path(folder)
        env = dict(PATH="/usr/bin:/bin", LC_ALL="C", HOME=str(repo),
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")

        def git(*argv, **kwargs):
            return subprocess.check_output([args.git, "-C", repo, *argv], env=env, **kwargs)
        git("clone", "-qb", "main", "--bare", str(args.bundle.resolve()), ".")
        assert git("rev-parse", "main^{tree}").decode().strip() == fixed.TREE
        inventory = {}
        for row in git("ls-tree", "-lrz", "main").split(b"\0"):
            if row:
                fields, name = row.split(b"\t", 1)
                mode, kind, oid, size = fields.decode().split()
                if mode in {"100644", "100755"} and kind == "blob" and int(size) >= binary.MINIMUM:
                    inventory.setdefault(oid, []).append(name.decode())
        assert len(inventory) == 230
        for oid, paths in sorted(inventory.items()):
            data = git("cat-file", "blob", oid)
            assert fixed.git_id(data) == oid
            is_binary = b"\0" in data[:8192] or any(Path(path).suffix.lower() in binary.BINARY_SUFFIXES for path in paths)
            old = evaluate(fixed.plan, data)
            new = evaluate(plan, data)
            stock = None
            selected = False
            if is_binary or not new["eligible"] or (new["eligible"] and not old["eligible"]):
                stock = len(git("pack-objects", "--stdout", "--no-reuse-object", "--no-reuse-delta",
                                input=(oid + "\n").encode()))
                selected = (new["eligible"] and not old["eligible"]
                            and new["private_pack_bytes_estimate"] + fixed.PAGE < stock)
            if selected:
                name = oid + Path(paths[0]).suffix
                (output / name).write_bytes(data)
                parts.append(dict(name=name, source_path=paths[0], oid=oid, logical_bytes=len(data),
                                  sha256=hashlib.sha256(data).hexdigest()))
            rows.append(dict(oid=oid, paths=paths, bytes=len(data), classified_binary=is_binary,
                             fixed=old, adaptive=new, stock_singleton_pack_bytes=stock,
                             selected_for_native_pair=selected))
    (output / "assets.json").write_text(json.dumps(parts, indent=2) + "\n")
    groups = {}
    for name, relevant in (("all", rows), ("binary", [r for r in rows if r["classified_binary"]])):
        declined = [r for r in relevant if not r["adaptive"]["eligible"]]
        groups[name] = dict(objects=len(relevant), fixed_eligible=sum(r["fixed"]["eligible"] for r in relevant),
                            adaptive_eligible=sum(r["adaptive"]["eligible"] for r in relevant),
                            fixed_plan_ns=sum(r["fixed"]["plan_ns"] for r in relevant),
                            adaptive_plan_ns=sum(r["adaptive"]["plan_ns"] for r in relevant),
                            adaptive_decline_ns=sum(r["adaptive"]["plan_ns"] for r in declined),
                            adaptive_decline_source_bytes=sum(r["bytes"] for r in declined),
                            adaptive_decline_emitted_pack_bytes=0,
                            adaptive_decline_stock_singleton_pack_bytes=sum(r["stock_singleton_pack_bytes"] for r in declined),
                            matched_pack_ids=sum(r["fixed"].get("pack_sha1") == r["adaptive"].get("pack_sha1")
                                                 for r in relevant if r["fixed"]["eligible"] and r["adaptive"]["eligible"]),
                            selected=sum(r["selected_for_native_pair"] for r in relevant))
    result = dict(status="COMPLETE", git_tree=fixed.TREE, bundle_sha256=fixed.BUNDLE_SHA,
                  total_screen_wall_ns=time.perf_counter_ns() - started,
                  git=subprocess.check_output([args.git, "--version"], text=True).strip(),
                  groups=groups, rows=rows)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("bundle", "assets", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--git", default="/usr/bin/git")
    screen(parser.parse_args())
