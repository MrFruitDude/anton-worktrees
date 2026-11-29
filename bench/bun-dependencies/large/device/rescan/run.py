"""Run counterbalanced, networkless QEMU/KVM trials of the Bun shared-range rescan."""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ORDER = ("baseline", "skip", "skip", "baseline")
BINARY_SHA = {"baseline": "5a53127c7019104bfce3cce7e717b14314466c9eaf126942d99c6bc2aa2230b2",
              "skip": "4d53802cf1962e1762a1c4659b0eb1827100dc935ec27d2b9fbfb8d8eacd22ea"}


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def run(args):
    queue_path = args.bench / "queue-compression" / "run.py"
    sys.path.insert(0, str(queue_path.parent))
    spec = importlib.util.spec_from_file_location("queue_stage", queue_path)
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    binaries = {name: getattr(args, name).resolve(strict=True) for name in BINARY_SHA}
    binary_sha = {name: sha(path) for name, path in binaries.items()}
    if args.strict_binaries and binary_sha != BINARY_SHA:
        raise ValueError("The binary digests differ from the original builds")
    paths = {
        "run.py": Path(__file__), "guest.py": HERE / "guest.py", "queue_stage.py": queue_path,
        "device_io.py": args.bench / "device_io.py", "fixture_guest.py": HERE.parent / "guest.py",
        "kernel": args.kernel, "qemu_launcher": args.qemu, "bios-256k.bin": args.bios_dir / "bios-256k.bin",
    }
    if args.qemu_real:
        paths["qemu_binary"] = args.qemu_real
    patch = subprocess.check_output([
        "git", "-C", str(args.bench), "diff", "--abbrev=7", "--src-prefix=c/", "--dst-prefix=w/",
        "43c076f8bf1844b6910ace92d296c232da91c0a3", "0cf9d604ae6c8c76912ee19535a933694e8559e6", "--", "src",
    ])
    patch_sha = hashlib.sha256(patch).hexdigest()
    assert patch_sha == "22d503282bdeb866d479d71e01b5f749321a7020026902a92bd943829deba945"
    record = {"status": "RUNNING", "base_commit": "43c076f8bf1844b6910ace92d296c232da91c0a3",
              "worker_sha256": binary_sha, "inputs_sha256": {name: sha(p) for name, p in paths.items()},
              "compression": "compress-force=zstd:3", "format": "data single, metadata DUP", "runs": []}
    record["inputs_sha256"]["physical-skip.patch"] = patch_sha
    assert not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="large-bun-rescan-qemu-", dir=args.scratch) as name:
        private = Path(name)
        root = private / "root"
        queue.stage(root)
        queue.dio.stage_binary(root, shutil.which("git"), "/usr/bin/git")
        for arm, binary in binaries.items():
            queue.dio.stage_binary(root, str(binary), f"/usr/bin/worker-{arm}")
        shutil.copy2(HERE / "guest.py", root / "bench" / "large_bun_guest.py")
        shutil.copy2(HERE.parent / "guest.py", root / "bench" / "device_guest.py")
        (root / "large-bun-rescan-vm").touch()
        (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/large_bun_guest.py\n")
        boot = private / "boot.ext4"
        queue.dio.create_disk(boot, 768 << 20, "mkfs.ext4", "-q", "-F", "-d", root)
        shutil.rmtree(root)
        queue.dio.save(args.output, record)
        for position, arm in enumerate(ORDER, 1):
            print(f"Guest {position}/4 ({arm})", flush=True)
            disk = private / "fixture.btrfs"
            queue.dio.create_disk(disk, 768 << 20, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
            proc = subprocess.run(
                [str(args.qemu), "-L", str(args.bios_dir), "-enable-kvm", "-cpu", "host",
                 "-m", "1536", "-smp", "2", "-display", "none", "-nodefaults", "-nic", "none",
                 "-serial", "stdio", "-no-reboot", "-kernel", str(args.kernel),
                 "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
                 "-drive", f"file={disk},format=raw,if=virtio,cache=none",
                 "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 arm={arm} position={position}"],
                capture_output=True, text=True, errors="replace", timeout=180,
            )
            match = re.search(r"^RESULT (\{[^\n]+\})", proc.stdout, re.M)
            if proc.returncode or match is None:
                raise RuntimeError((proc.stdout + proc.stderr)[-6000:])
            result = json.loads(match[1])
            assert result["arm"] == arm and result["position"] == position and result["verified"]
            if record["runs"]:
                assert result["fixture_sha256"] == record["runs"][0]["fixture_sha256"]
            record["runs"].append(result)
            queue.dio.save(args.output, record)
            disk.unlink()
        record["status"] = "COMPLETE"
        queue.dio.save(args.output, record)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bench", "baseline", "skip", "kernel", "qemu", "bios-dir", "scratch", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--qemu-real", type=Path)
    parser.add_argument("--strict-binaries", action="store_true", help="Require the original native build digests")
    run(parser.parse_args())
