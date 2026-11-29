"""Measure automatic directory discovery on private Btrfs virtual disks."""

import argparse
import hashlib
import json
import os
import selectors
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import sysconfig
import time

HERE = Path(__file__).resolve().parent
BENCH = HERE.parents[2]
sys.path.insert(0, str(BENCH))
import device_io as dio


def stage_python_runtime(root):
    for directory in ("proc", "sys", "dev", "tmp", "fixture", "bench", "bin"):
        (root / directory).mkdir(parents=True)
    dio.stage_binary(root, shutil.which("sh"), "/bin/sh")
    dio.stage_binary(root, sys.executable, "/usr/bin/python3")
    stdlib = Path(sysconfig.get_path("stdlib"))
    exclude = {"site-packages", "__pycache__", "test", "tests", "ensurepip", "idlelib"}
    for path in stdlib.rglob("*"):
        if exclude.intersection(path.relative_to(stdlib).parts):
            continue
        if path.suffix == ".so":
            dio.stage_binary(root, path)
        elif path.suffix == ".py":
            destination = root / path.relative_to("/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
    for name in ("device_io.py", "worktree_io.py"):
        shutil.copy2(BENCH / name, root / "bench")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def command(args, root, disk, *config):
    return ["nice", "-n", "10", args.qemu, "-L", args.bios_dir, "-enable-kvm",
            "-cpu", "host", "-m", "768", "-smp", "2", "-display", "none",
            "-nodefaults", "-nic", "none", "-serial", "stdio", "-no-reboot",
            "-kernel", args.kernel,
            "-drive", f"file={root},format=raw,if=virtio,snapshot=on",
            "-drive", f"file={disk},format=raw,if=virtio,cache=none",
            "-append", "root=/dev/vda rw init=/init console=ttyS0 panic=1 quiet "
            + " ".join(config)]


def boot(args, root, disk, *config):
    proc = subprocess.run(command(args, root, disk, *config), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=120, text=True, errors="replace")
    match = re.search(r"^DISCOVERY_RESULT (\{[^\n]+\})", proc.stdout, re.M)
    if proc.returncode or not match:
        raise RuntimeError(proc.stdout[-10000:])
    return json.loads(match[1])


def crash(args, root, disk, scenario):
    argv = command(args, root, disk, "mode=crash", f"scenario={scenario}")
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        output = bytearray()
        started = time.monotonic()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while time.monotonic() - started < 75:
                    if not selector.select(timeout=2):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    output.extend(chunk)
                    match = re.search(rb"^CRASH_READY (\{[^\r\n]+\})\r?\n", output, re.M)
                    if match:
                        proc.kill()
                        assert proc.wait(timeout=5) == -9
                        return json.loads(match[1])
            raise RuntimeError(output[-10000:].decode(errors="replace"))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("baseline", "candidate", "kernel", "qemu", "bios-dir", "output", "scratch"):
        p.add_argument(f"--{arg}", required=True, type=Path)
    p.add_argument("--pairs", default=4, type=int)
    p.add_argument("--cache", choices=("fresh", "primed"), nargs="+",
                   default=("fresh", "primed"))
    args = p.parse_args()
    arms = {name: getattr(args, name).resolve(strict=True)
            for name in ("baseline", "candidate")}
    binaries = {name: sha(path) for name, path in arms.items()}
    assert len(set(binaries.values())) == 2
    result = dict(binaries=binaries, kernel_sha256=sha(args.kernel),
                  harness={path.name: sha(path) for path in
                           (Path(__file__), HERE / "guest.py", BENCH / "device_io.py")},
                  qemu=subprocess.check_output([args.qemu, "--version"], text=True).splitlines()[0],
                  pairs_per_cache_and_flush=args.pairs, runs=[], crash_runs=[])
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="discovery-device-") as tmp:
        base = Path(tmp)
        root = base / "root"
        stage_python_runtime(root)
        (root / "discovery-io-vm").touch()
        for name, source in arms.items():
            dio.stage_binary(root, source, f"/usr/bin/{name}")
        dio.stage_binary(root, shutil.which("git"), "/usr/bin/git")
        shutil.copy2(HERE / "guest.py", root / "bench")
        init = root / "init"
        init.write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/guest.py\n")
        init.chmod(0o755)
        boot_disk = base / "root.ext4"
        template = base / "template.btrfs"
        dio.create_disk(boot_disk, 1 << 30, "mkfs.ext4", "-q", "-F", "-d", root)
        dio.create_disk(template, 1 << 30, "mkfs.btrfs", "-q", "-f",
                        "-d", "single", "-m", "dup")
        result["setup"] = boot(args, boot_disk, template, "mode=setup")
        for pair in range(args.pairs):
            modes = [(cache, flush) for cache in args.cache for flush in ("end", "each")]
            for cache, flush in (modes if pair % 2 == 0 else reversed(modes)):
                for arm in (arms if pair % 2 == 0 else reversed(arms)):
                    disk = base / "trial.btrfs"
                    dio.run("cp", "--sparse=always", template, disk)
                    try:
                        row = boot(args, boot_disk, disk, "mode=measure", f"arm={arm}",
                                   f"cache={cache}", f"flush={flush}")
                    finally:
                        disk.unlink()
                    assert row["fixture"] == result["setup"]["fixture"]
                    row.update(pair=pair, cache=cache, flush=flush, arm=arm)
                    result["runs"].append(row)
                    dio.save(args.output, result)
                    print(pair, cache, flush, arm, len(row["passes"]), row["total"], flush=True)
        crash_template = base / "crash-template.btrfs"
        dio.run("cp", "--sparse=always", template, crash_template)
        result["crash_setup"] = boot(args, boot_disk, crash_template, "mode=crash_setup")
        for scenario in ("missing", "stale"):
            disk = base / "crash-trial.btrfs"
            dio.run("cp", "--sparse=always", crash_template, disk)
            abrupt = crash(args, boot_disk, disk, scenario)
            recovered = boot(args, boot_disk, disk, "mode=recover", f"scenario={scenario}")
            before_hash = recovered["cursor_on_reboot"]
            expected_hash = abrupt["durable_cursor"]
            assert before_hash == expected_hash, (scenario, before_hash, expected_hash)
            for key in ("registry", "watch"):
                assert recovered["state_on_reboot"][key] == result["crash_setup"][key]
            result["crash_runs"].append(dict(scenario=scenario, abrupt=abrupt, recovered=recovered))
            dio.save(args.output, result)
            disk.unlink()
            print("recovered", scenario, recovered["passes"], flush=True)
    assert len(result["runs"]) == 4 * len(args.cache) * args.pairs
    result["complete"] = True
    dio.save(args.output, result)


if __name__ == "__main__":
    main()
