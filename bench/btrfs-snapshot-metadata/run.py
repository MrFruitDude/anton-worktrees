"""Boot matched networkless KVM Btrfs guests with synthetic Git history."""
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


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def main(args):
    scripts = Path(__file__).resolve().parent
    bench = args.bench.resolve(strict=True)
    queue_dir = bench / "queue-compression"
    sys.path.insert(0, str(queue_dir))
    spec = importlib.util.spec_from_file_location("queue_vm", queue_dir / "run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    args.output.mkdir(parents=True, mode=0o700, exist_ok=True)
    records = args.output / "results.json"
    headers = {"guest_sha256": sha(scripts / "guest.py"), "kernel_sha256": sha(args.kernel),
               "runner_sha256": sha(Path(__file__).resolve()), "pairs": args.pairs,
               "snapshot_index": args.snapshot_index}
    schedule = [(i, arm) for i in range(args.pairs)
                for arm in (("stock", "snapshot") if i % 2 == 0 else ("snapshot", "stock"))]
    result = headers | {"runs": []}
    if args.resume and records.exists():
        result = json.loads(records.read_text())
        assert all(result[k] == v for k, v in headers.items())
        assert [(row["pair"], row["arm"]) for row in result["runs"]] == schedule[:len(result["runs"])]
        assert all(row["verified"] for row in result["runs"])
    elif records.exists():
        raise ValueError("choose a fresh output directory or resume the verified prefix")
    schedule = schedule[len(result["runs"]):]
    if not schedule:
        return
    with tempfile.TemporaryDirectory(prefix="snapshot-guests-", dir=args.output) as temp:
        base = Path(temp)
        bootroot = base / "boot-root"
        queue.stage(bootroot)
        for program in ("git", "btrfs"):
            queue.dio.stage_binary(bootroot, shutil.which(program), "/usr/bin/" + program)
        shutil.copy2(bootroot / "bench/guest.py", bootroot / "bench/queue_guest.py")
        shutil.copy2(scripts / "guest.py", bootroot / "bench/snapshot_guest.py")
        (bootroot / "snapshot-vm").touch()
        (bootroot / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/snapshot_guest.py\n")
        boot = base / "boot.ext4"
        queue.dio.create_disk(boot, 384 << 20, "mkfs.ext4", "-q", "-F", "-d", bootroot)
        for pair, arm in schedule:
            print(f"Starting pair {pair + 1} ({arm})", flush=True)
            disk = base / "test.btrfs"
            queue.dio.create_disk(disk, 768 << 20, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
            arguments = [args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "768",
                         "-smp", "1", "-display", "none", "-nodefaults", "-nic", "none", "-serial", "stdio",
                         "-no-reboot", "-kernel", args.kernel,
                         "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
                         "-drive", f"file={disk},format=raw,if=virtio,cache=none", "-append",
                         f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 pair={pair} arm={arm} snapshot_index={args.snapshot_index}"]
            proc = subprocess.run(arguments, capture_output=True, text=True, errors="replace", timeout=240)
            (args.output / f"{pair}-{arm}.log").write_text(proc.stdout + proc.stderr)
            line = re.search(r"^RESULT (\{[^\n]+\})", proc.stdout, re.M)
            if proc.returncode or line is None:
                raise RuntimeError(f"Guest failed: {pair} {arm}")
            row = json.loads(line[1])
            assert (row["pair"], row["arm"], row["verified"]) == (pair, arm, True)
            if result["runs"]:
                assert [x["content"] for x in row["checkout"]] == [x["content"] for x in result["runs"][0]["checkout"]]
            result["runs"].append(row)
            checkpoint = records.with_suffix(".tmp")
            checkpoint.write_text(json.dumps(result, indent=2) + "\n")
            checkpoint.replace(records)
            disk.unlink()
            print(f"Verified pair {pair + 1} ({arm})", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("bench", "qemu", "kernel", "bios-dir", "output"):
        p.add_argument("--" + opt, required=True, type=Path)
    p.add_argument("--pairs", type=int, default=2)
    p.add_argument("--snapshot-index", choices=("reset", "refresh"), default="refresh")
    p.add_argument("--resume", action="store_true")
    ns = p.parse_args()
    assert ns.pairs >= 1
    ns.output = ns.output.resolve()
    main(ns)
