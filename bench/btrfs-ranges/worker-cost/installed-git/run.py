"""Replay the separately downloaded Anton CLI against the installed Git shim."""

import argparse
import importlib.util
import json
from pathlib import Path
import re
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
device = snapshots.device
cap = snapshots.cap


def trial():
    output = snapshots.output
    downloaded = snapshots.RC6
    invoked = []
    sha = Path("/bench/rc7.sha256").read_text().strip()
    assert cap.sha(downloaded) == sha
    assert output([downloaded, "--version"], {"PATH": "/usr/bin:/bin"})[0].strip() == (
        b"strata-worktrees 0.2.0-rc.7"
    )

    def alternate_cli(args, env):
        command, *rest = args
        if (isinstance(command, Path) and command.name == "anton-worktrees"
                and rest and rest[0] in {"register", "warm"}):
            if rest[0] == "register":
                env = env | {"PATH": "/usr/bin:/bin"}
            elif rest[0] == "warm":
                assert env["PATH"].startswith("/fixture/case/state/bin:")
            invoked.append(dict(command=rest[0], executable=str(downloaded),
                                shim_first_in_path=env["PATH"].startswith("/fixture/case/state/bin:")))
            args = [downloaded, *rest]
        return output(args, env)

    with (patch.object(snapshots, "RC6_SHA", sha),
          patch.object(snapshots, "output", alternate_cli)):
        result = snapshots.trial("rc7", 0)
    assert [event["command"] for event in invoked] == ["register", "warm"]
    assert result["original_pack"] == result["final_packs"]
    assert result["installed_identity"]["downloaded_cli_separate_inode"]
    result["downloaded_cli_calls"] = invoked
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "inventory", "rc7", "rc6-control", "qemu", "bios-dir", "kernel", "parent", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--rc7-sha256", required=True)
    parser.add_argument("--rc7-asset-url")
    parser.add_argument("--rc7-archive-sha256")
    args = parser.parse_args()
    assert re.fullmatch("[a-f0-9]{64}", args.rc7_sha256)
    assert not args.output.exists() and cap.sha(args.rc7) == args.rc7_sha256
    assert cap.sha(args.bundle) == snapshots.BUNDLE
    assert subprocess.check_output([args.rc7, "--version"]).strip() == b"strata-worktrees 0.2.0-rc.7"
    controls = json.loads(args.rc6_control.read_text())
    assert controls["status"] == "COMPLETE" and controls["rc6_sha256"] == snapshots.RC6_SHA
    assert controls["git_tree"] == snapshots.TREE and controls["source_sha256"] == snapshots.BUNDLE
    assert controls["inventory_sha256"] == cap.sha(args.inventory)
    rc6 = [row for row in controls["runs"] if row["arm"] == "rc6"]
    assert len(rc6) == 2
    assert all(row["checkouts"][-1]["seed_hits"] == 0 and row["linked_worktrees"] == 12 for row in rc6)
    assert all(row["warm"]["sealed_seed"] and row["original_pack"] == row["final_packs"] for row in rc6)
    args.git, args.binary = Path("/usr/bin/git"), args.rc7
    args.files, args.bytes, args.worktrees = 6001, None, snapshots.LINKED
    args.pairs, args.seed, args.idle = 1, None, None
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
            unit.write_text(unit.read_text().replace("/bench/background_device_io.py", "/bench/installed_git.py"))
            shutil.copy2(__file__, root / "bench/installed_git.py")
            shutil.copy2(REFERENCE, root / "bench/snapshots.py")
            for item in (cap.__file__, ALIGN / "public-corpus/inventory.py"):
                shutil.copy2(item, root / "bench")
            shutil.copy2(args.bundle, root / "fixture.bundle")
            shutil.copy2(args.inventory, root / "inventory.json")
            (root / "bench/rc7.sha256").write_text(args.rc7_sha256 + "\n")
            device.stage_binary(root, args.rc7, str(snapshots.RC6))
        else:
            size = 4 << 30
        make_disk(path, size, *mkfs)

    def run(command, *positional, **opts):
        if str(command[0]) == str(args.qemu):
            command = list(command)
            command[command.index("-m") + 1] = "3072"
            opts.update(stdin=subprocess.DEVNULL, timeout=300)
            vm = boot(command, *positional, **opts)
            print(vm.stdout.split("STRATARESULT ")[0][-7000:], file=sys.stderr, flush=True)
            return vm
        return boot(command, *positional, **opts)

    def describe(args, _):
        return metadata(args, "Shipping CLI dispatch on a fresh zstd Btrfs guest") | dict(
            status="RUNNING", git_tree=snapshots.TREE, inventory_sha256=cap.sha(args.inventory),
            rc6_reused_evidence_sha256=cap.sha(args.rc6_control), rc6_reused_controls=rc6,
            release_assets={
                "rc6": {"source": "previous independently downloaded and checksum-verified RC6 x86-64 glibc executable",
                        "sha256": snapshots.RC6_SHA},
                "rc7": {"source": "independently downloaded RC7 x86-64 glibc executable",
                        "sha256": args.rc7_sha256, "archive_url": args.rc7_asset_url,
                        "archive_sha256": args.rc7_archive_sha256},
            })

    def verify(result):
        arm, = result["runs"]
        assert arm["arm"] == "rc7" and arm["linked_worktrees"] == snapshots.LINKED
        assert arm["strict_fsck"] and arm["edit_isolated"] and arm["warm"]["sealed_seed"]
        assert arm["installed_identity"]["installed_cli_sha256"] == args.rc7_sha256
        result["dispatch_fix_verified"] = arm["checkouts"][-1]["seed_hits"] == snapshots.LINKED
        result["status"] = "COMPLETE"
        device.save(args.output, result)

    with (patch.object(device, "create_disk", stage), patch.object(device, "metadata", describe),
          patch.object(device, "order", lambda _: [(0, "rc7")]),
          patch.object(device, "validate", verify), patch.object(subprocess, "run", run)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        with patch.object(snapshots, "__file__", __file__):
            snapshots.guest()
    elif sys.argv[1:] == ["--trial"]:
        assert Path("/strata-bench-vm").is_file()
        print(json.dumps(trial()))
    else:
        main()
