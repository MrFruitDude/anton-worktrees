"""Compare two Rust workers on fresh networkless Btrfs block devices."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback


def guest():
    import guest as counters
    import device_io

    root = Path("/fixture")
    assert os.getpid() == 1 and Path("/buffered-vm").exists()
    counters.mount("proc", "/proc", "proc")
    counters.mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        counters.mount("devtmpfs", "/dev", "devtmpfs")
    args = dict(part.split("=", 1) for part in Path("/proc/cmdline").read_text().split() if "=" in part)
    arm = args["worker"]
    assert args["root"] == "/dev/vda" and arm in {"previous", "buffered"}
    counters.mount("/dev/vdb", root, "btrfs", 1024)
    control = counters.counter_control()
    repo = root / "source"
    other = root / "checkout"
    state = root / "state"
    state.mkdir(mode=0o700)
    env = dict(HOME="/tmp", PATH="/usr/bin:/bin", STRATA_HOME=str(state),
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")

    def command(*args):
        result = subprocess.run(args, capture_output=True, text=True, env=env)
        if result.returncode:
            raise RuntimeError((args, result.stderr))
        return result.stdout

    def git(directory, *args):
        return command("git", "-C", directory, "-c", "user.name=Fixture", "-c",
                       "user.email=benchmark@example.invalid", *args)

    command("git", "init", "-q", "--template=", "-b", "main", repo)
    rng = random.Random(674)
    names = [f"asset-{i:02}" for i in range(48)]
    for name in names:
        (repo / name).write_bytes(rng.randbytes(256 * 1024))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    git(repo, "worktree", "add", "-qb", "sibling", other)
    for i, name in enumerate(names):
        with (other / name).open("r+b") as stream:
            for block in range(i % 5, 64, 8):
                stream.seek(block * 4096)
                stream.write(rng.randbytes(4096))
    git(other, "add", ".")
    git(other, "commit", "-qm", "sibling")

    def manifest():
        return [[hashlib.sha256((tree / name).read_bytes()).hexdigest()
                 for name in names] for tree in (repo, other)]

    before = manifest()
    worker = "/usr/bin/" + arm
    command(worker, "watch", root)
    device_io.flush(root, True)
    Path("/proc/sys/vm/drop_caches").write_text("3\n")
    start = counters.sample()
    start_cpu, _ = counters.cpu()
    tick = time.monotonic()
    reports = []
    for _ in range(100):
        readings = [json.loads(line) for line in command(worker, "maintain").splitlines()]
        reports.extend(r for r in readings if "files_checked" in r)
        if readings and "limited" in readings[-1] and not readings[-1]["limited"]:
            break
    else:
        raise RuntimeError("unfinished queue")
    device_io.flush(root, True)
    wall = time.monotonic() - tick
    end_cpu, _ = counters.cpu()
    traffic = device_io.delta(start, counters.sample())
    assert reports and sum(r["partial"]["bytes_accepted"] for r in reports) == 48 * 56 * 4096
    assert manifest() == before
    assert all(not git(tree, "status", "--porcelain") for tree in (repo, other))
    probe = other / names[0]
    with probe.open("r+b") as stream:
        stream.seek(4096)
        byte = stream.read(1)
        stream.seek(4096)
        stream.write(bytes([byte[0] ^ 255]))
    assert hashlib.sha256((repo / names[0]).read_bytes()).hexdigest() == before[0][0]
    assert git(other, "status", "--porcelain").strip() == "M asset-00"
    return dict(arm=arm, pair=int(args["pair"]), control=control, io=traffic, guest_cpu=end_cpu-start_cpu,
                wall=wall, reports=reports, verified=True)


def host(args):
    bench = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(bench / "queue-compression"))
    spec = importlib.util.spec_from_file_location("queue_vm", bench / "queue-compression/run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    dio = queue.dio
    result = dict(workers={arm: queue.sha(getattr(args, arm)) for arm in ("previous", "buffered")},
                  kernel_sha256=queue.sha(args.kernel), runs=[])
    with tempfile.TemporaryDirectory() as name:
        base = Path(name)
        root = base / "root"
        queue.stage(root)
        for arm in result["workers"]:
            dio.stage_binary(root, str(getattr(args, arm).resolve()), "/usr/bin/" + arm)
        dio.stage_binary(root, shutil.which("git"), "/usr/bin/git")
        shutil.copy2(__file__, root / "bench/device.py")
        (root / "buffered-vm").touch()
        (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/device.py --guest\n")
        boot = base / "root.ext4"
        dio.create_disk(boot, 1 << 30, "mkfs.ext4", "-q", "-F", "-d", root)
        for pair in range(4):
            for arm in (("previous", "buffered") if pair % 2 == 0 else ("buffered", "previous")):
                disk = base / "worktrees.btrfs"
                dio.create_disk(disk, 1 << 30, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
                vm = subprocess.run([args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host",
                    "-m", "1024", "-smp", "2", "-display", "none", "-nodefaults", "-nic", "none",
                    "-serial", "stdio", "-no-reboot", "-kernel", args.kernel, "-drive",
                    f"file={boot},format=raw,if=virtio,snapshot=on", "-drive",
                    f"file={disk},format=raw,if=virtio,cache=none", "-append",
                    f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 worker={arm} pair={pair}"],
                    capture_output=True, text=True, errors="replace", timeout=120)
                match = re.search(r"^RESULT (\{[^\n]+\})", vm.stdout, re.M)
                if vm.returncode or not match:
                    raise RuntimeError((vm.stdout[-4000:], vm.stderr))
                row = json.loads(match[1])
                assert (row["pair"], row["arm"], row["verified"]) == (pair, arm, True)
                result["runs"].append(row)
                dio.save(args.output, result)
                print(pair, arm, row["io"], flush=True)
                disk.unlink()


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        assert os.getpid() == 1 and Path("/buffered-vm").exists()
        from guest import LIB
        try:
            print("RESULT " + json.dumps(guest()), flush=True)
        except Exception:
            traceback.print_exc()
        finally:
            LIB.reboot(0x4321fedc)
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        for name in ("previous", "buffered", "kernel", "qemu", "bios-dir", "output"):
            parser.add_argument("--" + name, type=Path, required=True)
        host(parser.parse_args())
