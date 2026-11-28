"""Run the public-source Btrfs snapshot benchmark in networkless KVM guests."""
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


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def main(args):
    scripts = Path(__file__).resolve().parent
    bench = scripts.parents[1]
    queue_dir = bench / "queue-compression"
    sys.path.insert(0, str(queue_dir))
    spec = importlib.util.spec_from_file_location("queue_vm", queue_dir / "run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    spec = importlib.util.spec_from_file_location(
        "volume_tools", bench / "btrfs-ranges/volume/volume.py",
    )
    volume_tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(volume_tools)
    headers = {
        "catalog_sha256": volume_tools.catalog_digest(args.catalog.resolve(strict=True)),
        "kernel_sha256": digest(args.kernel),
        "runner_sha256": digest(Path(__file__).resolve()),
        "guest_sha256": digest(scripts / "guest.py"),
        "snapshot_helper_sha256": digest(scripts.parent / "guest.py"),
        "corpus_helper_sha256": digest(bench / "t3_source_corpus.py"),
    }
    completed = args.output / "results.json"
    expected = [
        {"digest": sha, "files": count}
        for sha, count in json.loads((bench / "btrfs-ranges/volume/results.json").read_text())["runs"][0]["manifests"]
    ]
    schedule = [(pair, arm) for pair in range(args.pairs)
                for arm in (("stock", "snapshot") if pair % 2 == 0 else ("snapshot", "stock"))]
    result = headers | {"runs": []}
    if args.resume and completed.exists():
        result = json.loads(completed.read_text())
        assert all(result[k] == v for k, v in headers.items())
        assert [(r["pair"], r["arm"]) for r in result["runs"]] == schedule[:len(result["runs"])]
        assert all(r["verified"] and r["manifests"] == expected for r in result["runs"])
    elif completed.exists():
        raise ValueError("choose a fresh output directory or --resume")
    remaining = schedule[len(result["runs"]):]
    if not remaining:
        return
    with tempfile.TemporaryDirectory(prefix="public-snapshot-", dir=args.output) as name:
        run = Path(name)
        bootroot = run / "root"
        queue.stage(bootroot)
        for tool in ("git", "btrfs", "nice", "ionice"):
            queue.dio.stage_binary(bootroot, shutil.which(tool), "/usr/bin/" + tool)
        (bootroot / "usr/bin/git-upload-pack").symlink_to("git")
        shutil.copy2(bootroot / "bench/guest.py", bootroot / "bench/queue_guest.py")
        shutil.copy2(scripts.parent / "guest.py", bootroot / "bench/snapshot_helpers.py")
        shutil.copy2(bench / "t3_source_corpus.py", bootroot / "bench")
        shutil.copy2(scripts / "guest.py", bootroot / "bench/public_snapshot.py")
        shutil.copytree(args.catalog, bootroot / "catalog", symlinks=True)
        (bootroot / "public-snapshot-vm").touch()
        (bootroot / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/public_snapshot.py\n")
        boot = run / "guest.ext4"
        queue.dio.create_disk(boot, 1024 << 20, "mkfs.ext4", "-q", "-F", "-d", bootroot)
        for pair, arm in remaining:
            print(f"Booting pair {pair + 1}, {arm}", flush=True)
            disk = run / "test.btrfs"
            queue.dio.create_disk(disk, 4 << 30, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
            cmd = [args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "1536", "-smp", "2",
                   "-display", "none", "-nodefaults", "-nic", "none", "-serial", "stdio", "-no-reboot",
                   "-kernel", args.kernel, "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
                   "-drive", f"file={disk},format=raw,if=virtio,cache=none",
                   "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 pair={pair} arm={arm}"]
            proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=args.timeout)
            (args.output / f"{pair}-{arm}.log").write_text(proc.stdout + proc.stderr)
            line = re.search(r"^RESULT (\{[^\n]+\})", proc.stdout, re.M)
            if proc.returncode or not line:
                raise RuntimeError(f"Guest failed ({pair}, {arm}); inspect its private log")
            row = json.loads(line[1])
            assert (row["pair"], row["arm"], row["verified"]) == (pair, arm, True)
            assert row["manifests"] == expected
            result["runs"].append(row)
            temporary = completed.with_suffix(".tmp")
            temporary.write_text(json.dumps(result, indent=2) + "\n")
            temporary.replace(completed)
            disk.unlink()
            print(f"Verified pair {pair + 1}, {arm}", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("catalog", "qemu", "kernel", "bios-dir", "output"):
        p.add_argument("--" + name, required=True, type=Path)
    p.add_argument("--pairs", type=int, default=2)
    p.add_argument("--timeout", type=int, default=600)
    p.add_argument("--resume", action="store_true")
    a = p.parse_args()
    assert a.pairs > 0 and a.timeout > 0
    a.output = a.output.resolve()
    a.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    main(a)
