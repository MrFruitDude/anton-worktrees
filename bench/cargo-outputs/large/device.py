"""Run reversed pairs on four fresh compressed Btrfs virtual disks."""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in (
        "bench",
        "control",
        "candidate",
        "kernel",
        "qemu",
        "bios-dir",
        "samples",
        "inventory",
        "scratch",
        "output",
    ):
        p.add_argument("--" + name, type=lambda v: Path(v).resolve(), required=True)
    p.add_argument("--worktrees", type=int, choices=(4, 12), default=4)
    p.add_argument(
        "--baseline", choices=("stock", "control", "eager", "resident"), default="stock"
    )
    p.add_argument("--cache", choices=("warm", "cold"), default="warm")
    p.add_argument("--candidate-policy", choices=("eager", "resident"), default="eager")
    a = p.parse_args()
    assert not a.output.exists()
    studies = a.bench / "queue-compression"
    sys.path.insert(0, str(studies))
    spec = importlib.util.spec_from_file_location("queue_stage", studies / "run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    files = json.loads(a.inventory.read_text())["samples"]

    def sample_path(row):
        flat = a.samples / row["name"]
        nested = a.samples / row["profile"] / row["name"]
        if nested.is_file():
            return nested
        return flat

    assert all(sha(sample_path(f)) == f["sha256"] for f in files)
    record = {
        "status": "RUNNING",
        "worktrees": a.worktrees,
        "files": files,
        "workers": {arm: sha(getattr(a, arm)) for arm in ("control", "candidate")},
        "stock_git": a.baseline == "stock",
        "cold_maintenance": a.cache == "cold",
        "candidate_policy": a.candidate_policy,
        "runner_sha256": sha(Path(__file__)),
        "guest_sha256": sha(Path(__file__).with_name("device_guest.py")),
        "kernel_sha256": sha(a.kernel),
        "format": "Btrfs data single, metadata DUP, compress=zstd:3, noatime",
        "runs": [],
    }
    with tempfile.TemporaryDirectory(
        dir=a.scratch, prefix="anton-cargo-large-vm-"
    ) as tmp:
        base = Path(tmp)
        root = base / "root"
        queue.stage(root)
        for name in ("git", "ar"):
            queue.dio.stage_binary(root, shutil.which(name), f"/usr/bin/{name}")
        for arm in ("control", "candidate"):
            queue.dio.stage_binary(root, str(getattr(a, arm)), f"/usr/bin/{arm}")
        shutil.copy2(
            a.bench / "cargo-outputs/device/guest.py", root / "bench/cargo_device.py"
        )
        shutil.copy2(
            a.bench / "cargo-outputs/inventory.py", root / "bench/inventory.py"
        )
        shutil.copy2(
            Path(__file__).with_name("device_guest.py"), root / "bench/large_guest.py"
        )
        (root / "artifacts").mkdir()
        for f in files:
            folder = root / "artifacts" / f["profile"]
            folder.mkdir(exist_ok=True)
            shutil.copyfile(sample_path(f), folder / f["name"])
        (root / "files.json").write_text(json.dumps(files))
        (root / "init").write_text(
            "#!/bin/sh\nexec /usr/bin/python3 -B /bench/large_guest.py\n"
        )
        boot = base / "boot.ext4"
        queue.dio.create_disk(boot, 768 << 20, "mkfs.ext4", "-q", "-F", "-d", root)
        shutil.rmtree(root)
        queue.dio.save(a.output, record)
        for i, arm in enumerate((a.baseline, "candidate", "candidate", a.baseline)):
            print(i, arm, flush=True)
            volume = base / "fixture.btrfs"
            queue.dio.create_disk(
                volume, 768 << 20, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup"
            )
            load_before = os.getloadavg()
            proc = subprocess.run(
                [
                    a.qemu,
                    "-L",
                    a.bios_dir,
                    "-enable-kvm",
                    "-cpu",
                    "host",
                    "-m",
                    "1536",
                    "-smp",
                    "2",
                    "-display",
                    "none",
                    "-nodefaults",
                    "-nic",
                    "none",
                    "-serial",
                    "stdio",
                    "-no-reboot",
                    "-kernel",
                    a.kernel,
                    "-drive",
                    f"file={boot},format=raw,if=virtio,snapshot=on",
                    "-drive",
                    f"file={volume},format=raw,if=virtio,cache=none",
                    "-append",
                    f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 arm={arm} position={i} trees={a.worktrees} cache={a.cache} policy={a.candidate_policy}",
                ],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=240,
                check=False,
            )
            match = re.search(r"^RESULT (\{[^\n]+\})", proc.stdout, re.MULTILINE)
            if proc.returncode or not match:
                raise RuntimeError((proc.stdout + proc.stderr)[-4500:])
            r = json.loads(match[1])
            assert r["verified"] and r["arm"] == arm and r["position"] == i
            r["host_loadavg_before"] = load_before
            r["host_loadavg_after"] = os.getloadavg()
            record["runs"].append(r)
            queue.dio.save(a.output, record)
            volume.unlink()
        record["status"] = "COMPLETE"
        queue.dio.save(a.output, record)


if __name__ == "__main__":
    main()
