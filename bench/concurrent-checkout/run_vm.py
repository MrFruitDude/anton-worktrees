"""Boot a fresh four-vCPU Btrfs guest and virtual data disk for each observation."""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import device_io as io
from device_trials import ORDER


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for k in ("git", "old", "new", "qemu", "bios", "kernel", "scratch", "out"):
        p.add_argument("--" + k, type=Path, required=True)
    p.add_argument("--advice", action="store_true")
    a = p.parse_args()
    here = Path(__file__).resolve().parent
    bench = Path(io.__file__).resolve().parent
    spec = importlib.util.spec_from_file_location(
        "stage_guest", bench / "queue-compression/run.py"
    )
    stage = importlib.util.module_from_spec(spec)
    import sys

    sys.path.insert(0, str(bench / "queue-compression"))
    spec.loader.exec_module(stage)
    data = dict(
        status="RUNNING",
        vcpus=4,
        binaries={k: sha(getattr(a, k)) for k in ("git", "old", "new", "kernel")},
        runs=[],
    )
    with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
        folder = Path(tmp)
        root = folder / "root"
        stage.stage(root)
        for filename, source in (
            ("git", a.git),
            ("exclusive", a.old),
            ("shared", a.new),
        ):
            io.stage_binary(root, source, "/usr/bin/" + filename)
        scripts = ["reader_trials.py", "device_trials.py"]
        if a.advice:
            scripts.append("advice_trials.py")
        for script in scripts:
            shutil.copy2(here / script, root / "bench")
        (root / "init").write_text(
            "#!/bin/sh\nexport PATH=/usr/bin:/bin\nexec /usr/bin/python3 -B /bench/device_trials.py --guest\n"
        )
        boot = folder / "root.ext4"
        io.create_disk(boot, 1 << 30, "mkfs.ext4", "-q", "-F", "-d", root)
        schedule = ORDER
        if a.advice:
            from advice_trials import ORDER as schedule
        for block, arms in enumerate(schedule, 1):
            for arm in arms:
                disk = folder / "data.btrfs"
                io.create_disk(
                    disk, 2 << 30, "mkfs.btrfs", "-q", "-f", "-m", "dup", "-d", "single"
                )
                result_file = folder / "record.img"
                with result_file.open("wb") as record:
                    record.truncate(65536)
                cmd = [
                    a.qemu,
                    "-L",
                    a.bios,
                    "-enable-kvm",
                    "-cpu",
                    "host",
                    "-m",
                    "1536",
                    "-smp",
                    "4",
                    "-nodefaults",
                    "-nic",
                    "none",
                    "-display",
                    "none",
                    "-serial",
                    "stdio",
                    "-no-reboot",
                    "-kernel",
                    a.kernel,
                    "-drive",
                    f"file={boot},format=raw,if=virtio,snapshot=on",
                    "-drive",
                    f"file={disk},format=raw,if=virtio,cache=none",
                    "-drive",
                    f"file={result_file},format=raw,if=virtio,cache=none",
                    "-append",
                    f"root=/dev/vda rw init=/init console=ttyS0 panic=1 quiet arm={arm}",
                ]
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, errors="replace", timeout=180
                )
                record = result_file.read_bytes()
                length = int.from_bytes(record[:4], "little")
                payload = record[36 : 36 + length]
                if (
                    proc.returncode
                    or not length
                    or hashlib.sha256(payload).digest() != record[4:36]
                ):
                    raise RuntimeError((proc.stdout + proc.stderr)[-2400:])
                row = json.loads(payload)
                assert row["arm"] == arm and row["verified"] == 4
                data["runs"].append(dict(block=block, **row))
                print(block, arm, row["hits"], flush=True)
                a.out.write_text(json.dumps(data, indent=2) + "\n")
                disk.unlink()
    data["status"] = "COMPLETE"
    a.out.write_text(json.dumps(data, indent=2) + "\n")
