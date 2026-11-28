"""Run two reversed pairs on fresh, dedicated Btrfs devices in networkless guests."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
QUEUE = HERE.parents[1] / "queue-compression"
sys.path.insert(0, str(QUEUE))
spec = importlib.util.spec_from_file_location("queue_vm", QUEUE / "run.py")
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)

BINARY_SHA = "8502b7912de4ebed85683e364e207699a000582500360fa83778809ecd55cfdf"
DISK_BYTES = 768 << 20
ORDER = ((1, "single"), (1, "backlog"), (2, "backlog"), (2, "single"))


def measure(args):
    if queue.sha(args.binary) != BINARY_SHA:
        raise ValueError("expected the release binary identified in this experiment")
    result = dict(binary_sha256=BINARY_SHA, kernel_sha256=queue.sha(args.kernel),
                  guest_sha256=queue.sha(HERE / "guest.py"), runner_sha256=queue.sha(Path(__file__)),
                  device_bytes=DISK_BYTES, delay_s=0.25, vcpus=1, trials=[])
    args.output.mkdir(parents=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="backlog-guests-", dir=args.output) as name:
        temp = Path(name)
        root = temp / "boot-root"
        queue.stage(root)
        for program in ("git", "chattr", "nice", "ionice"):
            queue.dio.stage_binary(root, shutil.which(program), "/usr/bin/" + program)
        queue.dio.stage_binary(root, args.binary, "/usr/bin/strata-worktrees")
        shutil.move(root / "bench/guest.py", root / "bench/queue_guest.py")
        shutil.copy2(HERE / "guest.py", root / "bench/backlog_guest.py")
        (root / "backlog-device-vm").touch()
        (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/backlog_guest.py\n")
        boot = temp / "boot.ext4"
        queue.dio.create_disk(boot, 384 << 20, "mkfs.ext4", "-q", "-F", "-d", root)
        for pair, mode in ORDER:
            disk = temp / "test.btrfs"
            queue.dio.create_disk(disk, DISK_BYTES, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
            command = [args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "768",
                       "-smp", "1", "-display", "none", "-nodefaults", "-nic", "none", "-serial", "stdio",
                       "-no-reboot", "-kernel", args.kernel,
                       "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
                       "-drive", f"file={disk},format=raw,if=virtio,cache=none",
                       "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 "
                                  f"pair={pair} schedule={mode}"]
            print(f"Starting pair {pair} ({mode})", flush=True)
            trial = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=240)
            (args.output / f"{pair}-{mode}.log").write_text(trial.stdout + trial.stderr)
            match = re.search(r"^RESULT (\{[^\n]+\})", trial.stdout, re.M)
            if trial.returncode or match is None:
                raise RuntimeError(trial.stdout[-4000:] + trial.stderr[-4000:])
            row = json.loads(match[1])
            assert (row["pair"], row["mode"], row["verified_isolated_edit"]) == (pair, mode, True)
            if result["trials"]:
                reference = result["trials"][0]
                for phase in ("before", "after"):
                    assert row[phase] == reference[phase]
            result["trials"].append(row)
            queue.dio.save(args.output / "results.json", result)
            disk.unlink()
            print(f"Verified pair {pair} ({mode}): {row['io_drain']}", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for option in ("binary", "qemu", "kernel", "bios-dir", "output"):
        p.add_argument("--" + option, required=True, type=lambda path: Path(path).resolve())
    measure(p.parse_args())
