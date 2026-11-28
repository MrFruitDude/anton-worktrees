"""Run index clone controls on a disposable Btrfs image."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def main(args):
    scripts = Path(__file__).resolve().parent
    bench = args.bench.resolve(strict=True)
    queue_dir = bench / "queue-compression"
    sys.path.insert(0, str(queue_dir))
    spec = importlib.util.spec_from_file_location("queue_vm", queue_dir / "run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    args.output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=args.output) as name:
        root = Path(name)
        bootroot = root / "root"
        queue.stage(bootroot)
        for tool in ("git", "btrfs"):
            queue.dio.stage_binary(bootroot, shutil.which(tool), "/usr/bin/" + tool)
        shutil.copy2(bootroot / "bench/guest.py", bootroot / "bench/queue_guest.py")
        shutil.copy2(bench / "btrfs-snapshot-metadata/guest.py", bootroot / "bench/snapshot_helpers.py")
        shutil.copy2(scripts / "guest.py", bootroot / "bench/index_clone.py")
        (bootroot / "index-clone-vm").touch()
        (bootroot / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/index_clone.py\n")
        boot = root / "guest.ext4"
        queue.dio.create_disk(boot, 384 << 20, "mkfs.ext4", "-q", "-F", "-d", bootroot)
        disk = root / "test.btrfs"
        queue.dio.create_disk(disk, 768 << 20, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
        cmd = [args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "768", "-smp", "1",
               "-display", "none", "-nodefaults", "-nic", "none", "-serial", "stdio", "-no-reboot",
               "-kernel", args.kernel, "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
               "-drive", f"file={disk},format=raw,if=virtio,cache=none",
               "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 order={args.order} capacity={int(args.capacity)}"]
        print("Booting index reflink controls", flush=True)
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=300)
        (args.output / "guest.log").write_text(proc.stdout + proc.stderr)
        line = re.search(r"^RESULT (\{[^\n]+\})", proc.stdout, re.M)
        if proc.returncode or not line:
            raise RuntimeError("Index clone guest failed. Inspect guest.log.")
        row = json.loads(line[1])
        assert row["read_only_seed"] and set(row["arms"]) == {"stock", "indexclone"}
        (args.output / "results.json").write_text(json.dumps(row, indent=2) + "\n")
        print("Finished index reflink controls", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("bench", "qemu", "kernel", "bios-dir", "output"):
        p.add_argument("--" + opt, required=True, type=Path)
    p.add_argument("--order", choices=("stock-first", "indexclone-first"), default="stock-first")
    p.add_argument("--capacity", action="store_true")
    a = p.parse_args()
    a.output = a.output.resolve()
    main(a)
