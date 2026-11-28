"""Run a fresh source-shared snapshot guest with Btrfs zstd:3."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import run as baseline


def main(args):
    scripts = Path(__file__).resolve().parent
    bench = scripts.parents[1]
    queue_dir = bench / "queue-compression"
    sys.path.insert(0, str(queue_dir))
    spec = importlib.util.spec_from_file_location("queue_vm", queue_dir / "run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    spec = importlib.util.spec_from_file_location("volume_tools", bench / "btrfs-ranges/volume/volume.py")
    volume = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(volume)
    reference = json.loads(args.baseline.read_text())
    assert len(reference["runs"]) >= 2
    assert reference["runs"][1]["arm"] == "snapshot" and reference["runs"][1]["verified"]
    hashes = {
        "catalog_sha256": volume.catalog_digest(args.catalog.resolve(strict=True)),
        "kernel_sha256": baseline.digest(args.kernel),
        "runner_sha256": baseline.digest(Path(baseline.__file__).resolve()),
        "guest_sha256": baseline.digest(scripts / "guest.py"),
        "snapshot_helper_sha256": baseline.digest(scripts.parent / "guest.py"),
        "corpus_helper_sha256": baseline.digest(bench / "t3_source_corpus.py"),
    }
    assert all(hashes[k] == reference[k] for k in hashes)
    args.output.mkdir(mode=0o700, parents=True)
    with tempfile.TemporaryDirectory(dir=args.output) as name:
        root = Path(name)
        bootroot = root / "root"
        queue.stage(bootroot)
        for tool in ("git", "btrfs", "nice", "ionice"):
            queue.dio.stage_binary(bootroot, shutil.which(tool), "/usr/bin/" + tool)
        (bootroot / "usr/bin/git-upload-pack").symlink_to("git")
        shutil.copy2(bootroot / "bench/guest.py", bootroot / "bench/queue_guest.py")
        shutil.copy2(scripts.parent / "guest.py", bootroot / "bench/snapshot_helpers.py")
        shutil.copy2(bench / "t3_source_corpus.py", bootroot / "bench")
        shutil.copy2(scripts / "guest.py", bootroot / "bench/public_snapshot.py")
        for script in ("shared_seed.py", "zstd_guest.py"):
            shutil.copy2(scripts / script, bootroot / "bench")
        shutil.copytree(args.catalog, bootroot / "catalog", symlinks=True)
        (bootroot / "public-snapshot-vm").touch()
        if args.arm == "stock":
            (bootroot / "stock-zstd").touch()
        (bootroot / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/zstd_guest.py\n")
        boot = root / "guest.ext4"
        queue.dio.create_disk(boot, 1024 << 20, "mkfs.ext4", "-q", "-F", "-d", bootroot)
        disk = root / "test.btrfs"
        queue.dio.create_disk(disk, 4 << 30, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
        cmd = [args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "1536", "-smp", "2",
               "-display", "none", "-nodefaults", "-nic", "none", "-serial", "stdio", "-no-reboot",
               "-kernel", args.kernel, "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
               "-drive", f"file={disk},format=raw,if=virtio,cache=none",
               "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 pair=0 arm={args.arm}"]
        print(f"Booting zstd {args.arm} guest", flush=True)
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=args.timeout)
        (args.output / "zstd.log").write_text(proc.stdout + proc.stderr)
        line = re.search(r"^RESULT (\{[^\n]+\})", proc.stdout, re.M)
        if proc.returncode or not line:
            raise RuntimeError("Compressed guest failed; inspect its private log")
        row = json.loads(line[1])
        expected = next(trial for trial in reference["runs"] if trial["arm"] == args.arm)
        for key in ("arm", "verified", "manifests", "sparse_paths", "source_head", "revision_sample",
                    "dirty_edit_controls", "native_remove", "native_git"):
            assert row[key] == expected[key], key
        if args.arm == "snapshot":
            measurements = row["source_to_seed_shared"]
            assert measurements["seed_verified"] and measurements["kernel_comparison"]["accepted_bytes"] > 0
        assert row["compression"]["mount_option"] == "compress=zstd:3"
        result = hashes | {
            "compression_runner_sha256": baseline.digest(Path(__file__).resolve()),
            "sharing_guest_sha256": baseline.digest(scripts / "shared_seed.py"),
            "compression_guest_sha256": baseline.digest(scripts / "zstd_guest.py"),
            "run": row,
        }
        (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n")
        print(f"Verified zstd {args.arm} guest", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "catalog", "qemu", "kernel", "bios-dir", "output"):
        p.add_argument("--" + name, required=True, type=Path)
    p.add_argument("--arm", choices=("stock", "snapshot"), default="snapshot")
    p.add_argument("--timeout", type=int, default=600)
    main(p.parse_args())
