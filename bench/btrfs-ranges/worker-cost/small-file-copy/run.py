"""A/B on installed RC7 native worktree creation with a 2 KiB copy threshold."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ALIGN = HERE.parents[1] / "aligned-git-pack" if HERE != Path("/bench") else HERE
REFERENCE = (ALIGN / "fs-compression/snapshots/run.py" if HERE != Path("/bench")
             else HERE / "snapshots.py")
spec = importlib.util.spec_from_file_location("snapshots", REFERENCE)
snapshots = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshots)
device, cap = snapshots.device, snapshots.cap
LIMIT = 2048
ORDERS = (("ordinary", "small-copy"), ("small-copy", "ordinary"))
ENV = {"PATH": "/usr/bin:/bin"}


def trial(arm, pair):
    binary = Path("/usr/bin/strata-worktrees" if arm == "ordinary" else "/usr/bin/anton-copy")
    hashes = json.loads(Path("/bench/hashes.json").read_text())
    assert cap.sha(binary) == hashes[arm]
    assert snapshots.output([binary, "--version"], ENV)[0].strip() == b"strata-worktrees 0.2.0-rc.7"
    entries = snapshots.entries
    eligible = {}
    paths = []

    def check_sizes(repo, env):
        rows = entries(repo, env)
        sizes = [(name, (repo / name).stat().st_size) for mode, _, name in rows
                 if mode in {"100644", "100755"}]
        chosen = [(name, size) for name, size in sizes if 1 <= size <= LIMIT]
        paths.extend(name for name, _ in chosen)
        eligible.update(paths=len(chosen), content_bytes=sum(size for _, size in chosen),
                        all_regular_paths=len(sizes), sample_path=chosen[0][0])
        return rows

    with (patch.object(snapshots, "RC6", binary),
          patch.object(snapshots, "RC6_SHA", hashes[arm]),
          patch.object(snapshots, "entries", check_sizes)):
        result = snapshots.trial(arm, pair)
    assert result["original_pack"] == result["final_packs"] and result["object_count"] == 6374
    assert result["checkouts"][-1]["seed_hits"] == 12 and result["warm"]["sealed_seed"]
    assert all(result["pack_sharing"]["seed_extent_hits"])
    result["eligible_per_checkout"] = eligible
    root = Path("/fixture/case")
    seed, = (root / "state/seeds").glob("**/tree")

    def inline_count(directory):
        return sum(any(flags & cap.INLINE for _, _, _, flags in snapshots.extents(directory / name))
                   for name in paths)

    result["inline_eligible_paths"] = {"seed": inline_count(seed),
                                       "first_checkout": inline_count(root / "worktree-00")}
    result["threshold_bytes"] = LIMIT
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "inventory", "ordinary", "small-copy", "qemu", "bios-dir", "kernel",
                 "parent", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--tag-commit", required=True)
    parser.add_argument("--rustc", required=True)
    args = parser.parse_args()
    assert not args.output.exists() and cap.sha(args.bundle) == snapshots.BUNDLE
    hashes = {arm: cap.sha(path) for arm, path in
              (("ordinary", args.ordinary), ("small-copy", args.small_copy))}
    assert len(set(hashes.values())) == 2
    args.git, args.binary = Path("/usr/bin/git"), args.ordinary
    args.files, args.bytes, args.worktrees = 6001, None, 12
    args.pairs, args.seed, args.idle = 2, None, None
    args.source_sha256 = snapshots.BUNDLE
    make_disk, metadata, boot = device.create_disk, device.metadata, subprocess.run

    def stage(path, size, *mkfs):
        if path.name == "root.ext4":
            root = Path(mkfs[-1])
            empty = root / "empty.xz"
            with tarfile.open(empty, "w:xz"):
                pass
            snapshots.background.stage(root, empty)
            empty.unlink()
            (root / "etc/systemd/user/strata-worktrees.service").unlink()
            unit = root / "etc/systemd/system/bench.service"
            unit.write_text(unit.read_text().replace("/bench/background_device_io.py", "/bench/small_copy.py"))
            shutil.copy2(__file__, root / "bench/small_copy.py")
            shutil.copy2(REFERENCE, root / "bench/snapshots.py")
            for item in (cap.__file__, ALIGN / "public-corpus/inventory.py"):
                shutil.copy2(item, root / "bench")
            shutil.copy2(args.bundle, root / "fixture.bundle")
            shutil.copy2(args.inventory, root / "inventory.json")
            (root / "bench/hashes.json").write_text(json.dumps(hashes))
            device.stage_binary(root, args.small_copy, "/usr/bin/anton-copy")
        else:
            size = 4 << 30
        make_disk(path, size, *mkfs)

    def run(command, *params, **options):
        if str(command[0]) == str(args.qemu):
            command = list(command)
            command[command.index("-m") + 1] = "3072"
            options.update(stdin=subprocess.DEVNULL, timeout=300)
            vm = boot(command, *params, **options)
            print(vm.stdout.split("STRATARESULT ")[0][-7000:], file=sys.stderr, flush=True)
            return vm
        return boot(command, *params, **options)

    def describe(args, _):
        return metadata(args, "Fresh zstd Btrfs guests and matched source-built RC7 installers") | dict(
            status="RUNNING", git_tree=snapshots.TREE, inventory_sha256=cap.sha(args.inventory),
            rc7_commit=args.tag_commit, rustc=args.rustc, binary_sha256=hashes, orders=ORDERS,
            patch_sha256=cap.sha(HERE / "experiment.patch"), threshold_bytes=LIMIT)

    def verify(result):
        assert [row["arm"] for row in result["runs"]] == [arm for order in ORDERS for arm in order]
        for row in result["runs"]:
            assert row["strict_fsck"] and row["edit_isolated"] and row["cross_worktree_link_and_rename"]
            assert row["eligible_per_checkout"] == result["runs"][0]["eligible_per_checkout"]
            assert row["installed_identity"]["installed_cli_sha256"] == hashes[row["arm"]]
        result["status"] = "COMPLETE"
        device.save(args.output, result)

    with (patch.object(device, "create_disk", stage), patch.object(device, "metadata", describe),
          patch.object(device, "order", lambda _: [(i, arm) for i, order in enumerate(ORDERS) for arm in order]),
          patch.object(device, "validate", verify), patch.object(subprocess, "run", run)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        with patch.object(snapshots, "__file__", __file__):
            snapshots.guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        cmdline = dict(x.split("=", 1) for x in Path("/proc/cmdline").read_text().split() if "=" in x)
        print(json.dumps(trial(cmdline["strata_arm"], int(cmdline["strata_pair"]))))
    else:
        main()
