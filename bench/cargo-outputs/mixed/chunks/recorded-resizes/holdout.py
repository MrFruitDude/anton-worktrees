"""Measure real recorded resizes against an archive containing only their originals."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile


def select(rows, changes):
    by_path = {f"tree-{i:02}/{path}": (i, path, source) for i, path, _, source in rows}
    ranked = sorted(changes, key=lambda change: (change["bytes"], change["path"]))
    chosen, hashes = [], set()
    for quarter in range(4):
        start = quarter * len(ranked) // 4
        end = (quarter + 1) * len(ranked) // 4
        middle = (start + end - 1) / 2
        order = sorted(range(start, end), key=lambda pos: (abs(pos - middle), pos))
        change = next(ranked[pos] for pos in order
                      if hashes.isdisjoint((ranked[pos]["before"], ranked[pos]["after"])))
        hashes.update((change["before"], change["after"]))
        chosen.append((change, by_path[change["path"]]))
    if all(change["after_bytes"] < change["bytes"] for change, _ in chosen):
        growth = [change for change in ranked if change["after_bytes"] > change["bytes"]
                  and hashes.isdisjoint((change["before"], change["after"]))]
        change = growth[len(growth) // 2]
        chosen.append((change, by_path[change["path"]]))
    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "base-packer", "base-mount", "tool", "mount-binary", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    if args.output.exists():
        parser.error("choose a new result file")
    namespace = os.readlink("/proc/self/ns/mnt")
    prior = os.environ.get("ANTON_HOLDOUT_PARENT_NS")
    if prior is None:
        env = os.environ | {"ANTON_HOLDOUT_PARENT_NS": namespace}
        os.execvpe("unshare", ["unshare", "-Urnm", "--", sys.executable, "-B", *sys.argv], env)
    assert prior != namespace
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

    bench = runpy.run_path(str(Path(__file__).with_name("compare.py")))
    capacity, sha, read_input, mount = (bench[name] for name in ("capacity", "sha", "read_input", "mount"))
    assert sha(args.inventory) == bench["INVENTORY"]
    groups = json.loads(args.inventory.read_bytes())["groups"]
    rows, changes, *_ = bench["selection"](groups)
    chosen = select(rows, changes)
    expected, staged, final_rows, rows_report = [], [], [], []
    before_hashes = {change["before"] for change, _ in chosen}
    after_hashes = {change["after"] for change, _ in chosen}
    assert len(before_hashes) == len(after_hashes) == len(chosen)
    assert before_hashes.isdisjoint(after_hashes)

    with tempfile.TemporaryDirectory(prefix="holdout-", dir=args.scratch) as temp:
        root = Path(temp)
        for i, (change, (group, relative, donor)) in enumerate(chosen):
            store = root / "input" / f"tree-{i:02}"
            dest = store / relative
            dest.parent.mkdir(parents=True)
            source = Path(groups[group]["root"]) / relative
            with read_input(source) as original, dest.open("xb") as out:
                shutil.copyfileobj(original, out, 1 << 20)
            assert sha(dest) == change["before"]
            staged.append(dict(root=str(store),
                               files={relative: dict(bytes=change["bytes"], sha256=change["before"])}))
            expected.append(change | dict(path=f"tree-{i:02}/{relative}"))
            final_rows.append((i, relative, dict(bytes=change["after_bytes"], sha256=change["after"]), donor))
            with read_input(donor) as final_content:
                compressed = subprocess.check_output(
                    ["zstd", "-q", "-3", "-c", f"--stream-size={change['after_bytes']}"],
                    stdin=final_content, timeout=60)
            rows_report.append(dict(before_bytes=change["bytes"], after_bytes=change["after_bytes"],
                                    original_sha256=change["before"], final_sha256=change["after"],
                                    full_final_zstd3_bytes=len(compressed)))
        inventory = root / "inputs.json"
        inventory.write_text(json.dumps(dict(groups=staged)))
        archive = root / "holdout.anton"
        base_pack = json.loads(capacity.command(args.base_packer, "pack", inventory, archive,
                                                "gear", "4096", "12", "114688", "true"))
        assert base_pack["files"] == len(final_rows)
        source_archive_sha = sha(archive)
        control = root / "control"
        control.mkdir()
        layers = control / "layers"
        layers.mkdir()
        trees = capacity.make_trees(control, staged)
        with mount(args.base_mount, archive, root) as (lower, _, _):
            with capacity.connect(layers, trees, lower):
                bench["write_resizes"](trees, final_rows, {(i, rel): 0 for i, rel, _, _ in final_rows})
                assert bench["files_check"](final_rows, trees) == len(final_rows)
        oracle = root / "oracle.json"
        oracle.write_text(json.dumps(expected))
        sidecar = root / "changes.side"
        pack_json, timing = bench["timed"](lambda: capacity.command(
            args.tool, "pack", archive, layers, oracle, sidecar), children=True)
        pack = json.loads(pack_json)
        assert pack["files"] == len(final_rows) and pack["sidecar_version"] == 2
        assert pack.get("peer_files", 0) == 0
        shutil.rmtree(control)
        shutil.rmtree(root / "input")
        checkpoint = root / "checkpoint"
        checkpoint.mkdir()
        trees = capacity.make_trees(checkpoint, staged)
        verification = bench["roundtrip"](
            args.mount_binary, archive, root, checkpoint, trees, final_rows, {}, sidecar)
        assert sha(archive) == source_archive_sha
        report = dict(state="complete", recorded_paths=len(final_rows), rows=rows_report,
                      all_final_hashes_absent_from_holdout_base=True,
                      base_archive_bytes=archive.stat().st_size, base_archive_sha256=source_archive_sha,
                      final_logical_bytes=sum(row["after_bytes"] for row in rows_report),
                      full_final_zstd3_bytes=sum(row["full_final_zstd3_bytes"] for row in rows_report),
                      sidecar_bytes=sidecar.stat().st_size, sidecar_sha256=sha(sidecar),
                      base_pack=base_pack, pack=pack, pack_process=timing, mount=verification,
                      inventory_sha256=bench["INVENTORY"],
                      binary_sha256={name: sha(getattr(args, name))
                                     for name in ("base_packer", "base_mount", "tool", "mount_binary")},
                      runner_sha256=sha(Path(__file__)))
    assert sha(args.inventory) == bench["INVENTORY"]
    report["scratch_removed"] = not Path(temp).exists()
    with args.output.open("x") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")


if __name__ == "__main__":
    main()
