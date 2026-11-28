"""Compare plain and zstd volumes on the pinned public T3 corpus."""
import argparse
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


def host(args):
    bench = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(bench / "queue-compression"))
    spec = importlib.util.spec_from_file_location("queue_vm", bench / "queue-compression/run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    dio = queue.dio
    result = dict(worker_sha256=queue.sha(args.binary),
                  kernel_sha256=queue.sha(args.kernel), runs=[])
    with tempfile.TemporaryDirectory() as name:
        base = Path(name)
        root = base / "root"
        queue.stage(root)
        dio.stage_binary(root, str(args.binary.resolve()), "/usr/bin/worker")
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
        for pair in range(2):
            for arm in (("plain", "zstd") if pair % 2 == 0 else ("zstd", "plain")):
                disk = base / "worktrees.btrfs"
                dio.create_disk(disk, 4 << 30, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
                vm = subprocess.run([args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host",
                    "-m", "1536", "-smp", "2", "-display", "none", "-nodefaults", "-nic", "none",
                    "-serial", "stdio", "-no-reboot", "-kernel", args.kernel, "-drive",
                    f"file={boot},format=raw,if=virtio,snapshot=on", "-drive",
                    f"file={disk},format=raw,if=virtio,cache=none", "-append",
                    f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 worker={arm} pair={pair}"],
                    capture_output=True, text=True, errors="replace", timeout=900)
                match = re.search(r"^RESULT (\{[^\n]+\})", vm.stdout, re.M)
                if vm.returncode or not match:
                    raise RuntimeError((vm.stdout[-4000:], vm.stderr))
                row = json.loads(match[1])
                assert (row["pair"], row["arm"], row["verified"]) == (pair, arm, True)
                result["runs"].append(row)
                dio.save(args.output, result)
                print(pair, arm, row["allocation"], flush=True)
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
        host(parser.parse_args())
