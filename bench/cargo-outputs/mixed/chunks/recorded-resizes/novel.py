"""Check a novel growth absent from every file in the pinned V5 archive."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "archive", "base-mount", "tool", "mount-binary", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    if args.output.exists():
        parser.error("choose a new result file")
    namespace = os.readlink("/proc/self/ns/mnt")
    prior = os.environ.get("ANTON_NOVEL_PARENT_NS")
    if prior is None:
        env = os.environ | {"ANTON_NOVEL_PARENT_NS": namespace}
        os.execvpe("unshare", ["unshare", "-Urnm", "--", sys.executable, "-B", *sys.argv], env)
    assert prior != namespace
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

    bench = runpy.run_path(str(Path(__file__).with_name("compare.py")))
    sha, capacity, mount = (bench[name] for name in ("sha", "capacity", "mount"))
    assert sha(args.inventory) == bench["INVENTORY"] and sha(args.archive) == bench["BASE"]
    groups = json.loads(args.inventory.read_bytes())["groups"]
    original_path, original = next((path, record) for path, record in sorted(groups[0]["files"].items())
                                   if 1 <= record["bytes"] <= 1 << 20)
    final_bytes = original["bytes"] + (128 << 10)
    suffix = hashlib.shake_256(b"Anton recorded resize novel-growth probe").digest(128 << 10)
    original_file = Path(groups[0]["root"]) / original_path
    with bench["read_input"](original_file) as original_handle:
        before = hashlib.file_digest(original_handle, "sha256")
    assert before.hexdigest() == original["sha256"]
    before.update(suffix)
    novel_hash = before.hexdigest()
    archive_hashes = {record["sha256"] for group in groups for record in group["files"].values()}
    assert novel_hash not in archive_hashes

    with tempfile.TemporaryDirectory(prefix="novel-resize-", dir=args.scratch) as temp:
        root = Path(temp)
        control = root / "control"
        control.mkdir()
        control_layers = control / "layers"
        control_layers.mkdir()
        trees = capacity.make_trees(control, groups[:1])
        with mount(args.base_mount, args.archive, root) as (lower, _, _):
            with capacity.connect(control_layers, trees, lower):
                path = trees[0] / original_path
                with path.open("ab") as dst:
                    dst.write(suffix)
                assert path.stat().st_size == final_bytes and capacity.digest(path) == novel_hash
        oracle = root / "oracle.json"
        oracle.write_text(json.dumps([dict(path=f"tree-00/{original_path}", before=original["sha256"],
                                          after=novel_hash, bytes=original["bytes"], after_bytes=final_bytes)]))
        sidecar = root / "novel.side"
        pack = json.loads(capacity.command(args.tool, "pack", args.archive, control_layers, oracle, sidecar))
        assert pack["files"] == 1 and pack["recipe_pieces"] > 0
        with sidecar.open("rb") as handle:
            assert handle.read(8) == b"ANTUPP02"
        checkpoint = root / "checkpoint"
        checkpoint.mkdir()
        checkpoint_layers = checkpoint / "layers"
        checkpoint_layers.mkdir()
        trees = capacity.make_trees(checkpoint, groups[:1])
        with mount(args.mount_binary, args.archive, root, sidecar) as (lower, endpoint, _):
            with capacity.connect(checkpoint_layers, trees, lower):
                path = trees[0] / original_path
                assert path.stat().st_size == final_bytes and capacity.digest(path) == novel_hash
                with path.open("rb") as handle:
                    handle.seek(original["bytes"] - 1)
                    assert handle.read()[1:] == suffix
                    assert handle.read(1) == b""
                fuse = bench["telemetry"](endpoint)
                assert fuse["decode_errors"] == 0
        assert not os.path.ismount(lower) and not os.path.ismount(trees[0] / "target")
        report = dict(state="complete", before_bytes=original["bytes"], after_bytes=final_bytes,
                      novel_sha256=novel_hash, archive_unique_hashes_checked=len(archive_hashes),
                      result_absent_from_all_archived_hashes=True, sidecar_magic="ANTUPP02",
                      sidecar_sha256=sha(sidecar), verified_size_hash_boundary_and_eof=True,
                      unmounted=True, fuse=fuse, pack=pack, inventory_sha256=bench["INVENTORY"],
                      archive_sha256=bench["BASE"], tool_sha256=sha(args.tool),
                      mount_sha256=sha(args.mount_binary), runner_sha256=sha(Path(__file__)))
    assert sha(args.archive) == bench["BASE"]
    report["scratch_removed"] = not Path(temp).exists()
    with args.output.open("x") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")


if __name__ == "__main__":
    main()
