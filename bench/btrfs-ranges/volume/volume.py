"""Compare plain and zstd volumes on the pinned public T3 corpus."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import traceback


def catalog_digest(root):
    """Pin the catalog layout as well as its Git contents when resuming."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = os.fsencode(path.relative_to(root))
        if path.is_symlink():
            record = b"link " + os.fsencode(path.readlink())
        elif path.is_file():
            with path.open("rb") as handle:
                record = b"file " + hashlib.file_digest(handle, "sha256").digest()
        else:
            continue
        digest.update(relative + b"\0" + record + b"\0")
    return digest.hexdigest()


def checked_manifests(row, expected=None):
    manifests = row.get("manifests", [])
    if (len(manifests) != 13
            or any(not re.fullmatch(r"[0-9a-f]{64}", digest) or count <= 0 for digest, count in manifests)
            or sum(count for _, count in manifests) != 78259
            or (expected is not None and manifests != expected)):
        raise ValueError("trial does not match the pinned worktree manifests")
    return manifests


def host(args):
    bench = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(bench / "queue-compression"))
    spec = importlib.util.spec_from_file_location("queue_vm", bench / "queue-compression/run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    dio = queue.dio
    result = dict(worker_sha256=queue.sha(args.binary),
                  kernel_sha256=queue.sha(args.kernel), catalog_sha256=catalog_digest(args.catalog), runs=[])
    workers = {"baseline": args.binary}
    for labels in args.compare:
        label, separator, path = labels.partition("=")
        if not separator or not re.fullmatch(r"[a-z][a-z0-9-]*", label) or label in workers:
            raise ValueError("expected a unique worker name and path: --compare name=path")
        workers[label] = Path(path)
    if args.pairs < 1:
        raise ValueError("pairs must be positive")
    result["workers"] = {key: queue.sha(path) for key, path in workers.items()}
    volumes = ("plain", "zstd") if args.volume == "both" else (args.volume,)
    schedule = [(vol, worker) for vol in volumes for worker in workers]
    trials = [(pair, arm, name) for pair in range(args.pairs)
              for arm, name in (schedule if pair % 2 == 0 else reversed(schedule))]
    expected_manifests = None
    if args.resume and args.output.exists():
        saved = json.loads(args.output.read_text())
        if any(saved.get(key) != result[key] for key in ("worker_sha256", "workers", "kernel_sha256", "catalog_sha256")):
            raise ValueError("checkpoint binary, kernel or catalog digest differs")
        completed = [(r["pair"], r["arm"], r["variant"]) for r in saved["runs"]]
        if completed != trials[:len(completed)] or any(
            row.get("verified") is not True or row.get("queue", {}).get("rows") != 78259
            for row in saved["runs"]
        ):
            raise ValueError("checkpoint does not contain the verified trial prefix")
        for row in saved["runs"]:
            expected_manifests = checked_manifests(row, expected_manifests)
        result = saved
        trials = trials[len(completed):]
    if not trials:
        return
    with tempfile.TemporaryDirectory() as name:
        base = Path(name)
        root = base / "root"
        queue.stage(root)
        for label, binary in workers.items():
            dio.stage_binary(root, str(binary.resolve()), "/usr/bin/worker-" + label)
        for tool in ("git", "nice", "ionice"):
            dio.stage_binary(root, shutil.which(tool), "/usr/bin/" + tool)
        (root / "usr/bin/git-upload-pack").symlink_to("git")
        # Only the public bare fixture is included on this offline boot disk.
        shutil.copytree(args.catalog,root/"catalog",symlinks=True)
        shutil.copy2(bench/"t3_source_corpus.py",root/"bench")
        shutil.copy2(Path(__file__).with_name("guest_volume.py"),root/"bench")
        shutil.copy2(__file__,root/"bench/volume.py")
        (root/"volume-vm").touch()
        (root/"init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/volume.py --guest\n")
        boot = base / "root.ext4"
        dio.create_disk(boot, 1 << 30, "mkfs.ext4", "-q", "-F", "-d", root)
        for pair, arm, worker in trials:
            disk = base / "worktrees.btrfs"
            dio.create_disk(disk, 4 << 30, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
            vm = subprocess.run([args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host",
                "-m", "1536", "-smp", "2", "-display", "none", "-nodefaults", "-nic", "none",
                "-serial", "stdio", "-no-reboot", "-kernel", args.kernel, "-drive",
                f"file={boot},format=raw,if=virtio,snapshot=on", "-drive",
                f"file={disk},format=raw,if=virtio,cache=none", "-append",
                f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 worker={arm} variant={worker} pair={pair}"],
                capture_output=True, text=True, errors="replace", timeout=args.timeout)
            match = re.search(r"^RESULT (\{[^\n]+\})", vm.stdout, re.M)
            if vm.returncode or not match:
                raise RuntimeError((vm.stdout[-4000:], vm.stderr))
            row = json.loads(match[1])
            assert (row["pair"], row["arm"], row["verified"]) == (pair, arm, True)
            assert row["variant"] == worker
            expected_manifests = checked_manifests(row, expected_manifests)
            result["runs"].append(row)
            dio.save(args.output, result)
            print(pair, arm, worker, row["allocation"], flush=True)
            disk.unlink()


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        assert os.getpid() == 1 and Path("/volume-vm").exists()
        from guest_volume import measure
        from guest import LIB
        try:
            print("RESULT " + json.dumps(measure()), flush=True)
        except Exception:
            traceback.print_exc()
        finally:
            LIB.reboot(0x4321fedc)
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        for name in ("binary", "catalog", "kernel", "qemu", "bios-dir", "output"):
            parser.add_argument("--" + name, type=Path, required=True)
        parser.add_argument("--pairs", type=int, default=2)
        parser.add_argument("--volume", choices=("both", "plain", "zstd"), default="both")
        parser.add_argument("--compare", action="append", default=[], metavar="NAME=PATH")
        parser.add_argument("--resume", action="store_true")
        parser.add_argument("--timeout", type=int, default=2400, help="seconds allowed per guest")
        host(parser.parse_args())
