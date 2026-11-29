"""Measure the existing worktree fixture on dedicated virtual block devices."""

import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import random
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from unittest.mock import patch

import worktree_io

KEYS = ("read_bytes", "read_ops", "write_bytes", "write_ops")
MAC_KEYS = ("Bytes (Read)", "Operations (Read)", "Bytes (Write)", "Operations (Write)")


def run(*argv):
    return subprocess.check_output(argv, stderr=subprocess.PIPE)


def linux_stats(raw):
    fields = [int(part) for part in raw.split()]
    return dict(zip(KEYS, (fields[2] * 512, fields[0], fields[6] * 512, fields[4])))


def descendants(node):
    yield node
    for child in node.get("IORegistryEntryChildren", []):
        yield from descendants(child)


def mac_stats(registry, bsd):
    matches = []
    for root in registry:
        for node in descendants(root):
            stats = node.get("Statistics", {})
            if (all(key in stats for key in MAC_KEYS) and
                any(child.get("BSD Name") == bsd and child.get("Whole") is True
                    for child in node.get("IORegistryEntryChildren", []))):
                matches.append(dict(zip(KEYS, (stats[key] for key in MAC_KEYS))))
    if len(matches) != 1:
        raise ValueError(f"expected one block driver for {bsd}, found {len(matches)}")
    return matches[0]


def delta(start, end):
    result = {key: end[key] - start[key] for key in KEYS}
    if min(result.values()) < 0:
        raise RuntimeError("block counters reset during trial")
    return result


def flush(root, linux):
    libc = ctypes.CDLL(None, use_errno=True)
    if linux:
        fd = os.open(root, os.O_RDONLY)
        try:
            status = libc.syncfs(fd)
        finally:
            os.close(fd)
    else:
        status = libc.sync_volume_np(os.fsencode(root), 1)  # SYNC_VOLUME_WAIT
    if status:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno), root)


@contextmanager
def apfs(base, *, owners=False):
    mount = base / "apfs"
    mount.mkdir()
    image = base / "private.sparseimage"
    run("hdiutil", "create", "-quiet", "-size", "2g", "-fs", "APFS", "-type", "SPARSE", image)
    ownership = ["-owners", "on"] if owners else []
    attached = plistlib.loads(run("hdiutil", "attach", "-plist", "-nobrowse", *ownership,
                                  "-mountpoint", mount, image))
    try:
        devices = attached["system-entities"]
        # The image's physical store precedes the synthesized APFS container.
        whole = next(row["dev-entry"] for row in devices
                     if re.fullmatch(r"/dev/disk[0-9]+", row["dev-entry"]))
        bsd = Path(whole).name

        def sample():
            return mac_stats(plistlib.loads(run("ioreg", "-l", "-r", "-c", "IOBlockStorageDriver",
                                                "-a")), bsd)

        yield mount, bsd, sample
    finally:
        run("diskutil", "eject", mount)


def measure_trial(args, root, arm, pair, linux, bsd, sample):
    flush(root, linux)
    probe = root / "block-counter-control"
    payload = random.Random(41).randbytes(1024 * 1024)
    before = sample()
    with probe.open("wb") as stream:
        if not linux:
            fcntl.fcntl(stream, 48, 1)  # F_NOCACHE
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
        if linux:
            os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    flush(root, linux)
    written = sample()
    with probe.open("rb") as stream:
        if not linux:
            fcntl.fcntl(stream, 48, 1)
        if stream.read() != payload:
            raise RuntimeError("counter control payload mismatch")
    read = sample()
    control = {"write": delta(before, written), "read": delta(written, read)}
    if not (control["write"]["write_bytes"] >= len(payload) and
            control["read"]["read_bytes"] >= len(payload) and
            control["write"]["write_ops"] and control["read"]["read_ops"]):
        raise RuntimeError(f"block counter control failed for {bsd}: {control}")
    probe.unlink()
    flush(root, linux)

    baseline = sample()
    digests = []

    def measure(action):
        start = sample()
        measurement, output = original_measure(action)
        flush(root, linux)
        end = sample()
        measurement["block_io"] = delta(start, end)
        if isinstance(output, str) and re.fullmatch(r"[a-f0-9]{64}\n", output):
            digests.append(output.strip())
        return measurement, output

    original_measure = worktree_io.measure
    with patch.object(worktree_io, "measure", measure):
        row = worktree_io.trial(args, root, arm, pair, linux)
    flush(root, linux)
    row.update(device=bsd, counter_control=control, total_block_io=delta(baseline, sample()),
               checkout_sha256=digests)
    if "error" not in row:
        if len(digests) != args.worktrees or (arm == "strata" and
                any(entry["path"] != "seed-hit" for entry in row["worktrees"])):
            raise RuntimeError("missing fixture checksums or seed hits")
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--git", type=Path, default=Path("/usr/bin/git"))
    parser.add_argument("--parent", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--guest", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--qemu", type=Path)
    parser.add_argument("--bios-dir", type=Path)
    parser.add_argument("--kernel", type=Path)
    parser.add_argument("--source-sha256", default=os.environ.get("STRATA_BENCH_SOURCE_SHA256"))
    args = parser.parse_args()
    args.binary = args.binary.resolve(strict=True)
    args.git = args.git.resolve(strict=True)
    args.files, args.bytes, args.worktrees, args.pairs, args.seed, args.idle = (
        128, 131072, 4, 4, 73, 1)
    if args.guest:
        guest(args)
        return
    if platform.system() == "Linux":
        if not all((args.qemu, args.bios_dir, args.kernel)):
            parser.error("Linux requires --qemu, --bios-dir and --kernel")
        linux_host(args)
        return
    if platform.system() != "Darwin":
        parser.error("supported hosts are Linux and macOS")
    result = metadata(args, "Private hdiutil image IOBlockStorageDriver; sync_volume_np(WAIT)")
    for pair, arm in order(args):
        with tempfile.TemporaryDirectory(dir=args.parent, prefix="strata-device-") as tmp:
            with apfs(Path(tmp).resolve()) as (root, bsd, sample):
                result["runs"].append(measure_trial(args, root, arm, pair, False, bsd, sample))
        save(args.output, result)
    validate(result)


def order(args):
    orders = [("git", "strata"), ("strata", "git")] * (args.pairs // 2)
    random.Random(args.seed).shuffle(orders)
    return [(pair, arm) for pair, arms in enumerate(orders) for arm in arms]


def metadata(args, method):
    return {"platform": platform.platform(), "method": method,
            "scope": "Virtual device block I/O including filesystem metadata. "
                     "Excludes physical SSD I/O and wear. Natural filesystem cache state.",
            "binary_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
            "source_sha256": args.source_sha256,
            "git_version": run(args.git, "--version").decode().strip(),
            "fixture": {key: getattr(args, key) for key in
                        ("files", "bytes", "worktrees", "pairs", "seed", "idle")},
            "runs": []}


def save(path, result):
    stage = path.with_suffix(".partial.json")
    stage.write_text(json.dumps(result, indent=2) + "\n")
    stage.replace(path)


def validate(result):
    for pair in range(result["fixture"]["pairs"]):
        rows = [row for row in result["runs"] if row["pair"] == pair]
        if (len(rows) != 2 or {row["arm"] for row in rows} != {"git", "strata"} or
            any("error" in row or "cleanup_error" in row for row in rows) or
            rows[0]["checkout_sha256"] != rows[1]["checkout_sha256"]):
            raise RuntimeError(f"invalid pair {pair}")


def guest(args):
    if os.getpid() != 1 or not Path("/strata-bench-vm").is_file():
        raise RuntimeError("guest mode requires the dedicated boot image")
    os.environ["PATH"] = "/usr/bin:/bin"
    libc = ctypes.CDLL(None, use_errno=True)

    def mount(source, target, filesystem, flags=0):
        if libc.mount(source, target, filesystem, ctypes.c_ulong(flags), None):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), os.fsdecode(target))

    mount(b"proc", b"/proc", b"proc")
    mount(b"sysfs", b"/sys", b"sysfs")
    if not Path("/dev/vdb").exists():
        mount(b"devtmpfs", b"/dev", b"devtmpfs")
    cmdline = dict(arg.split("=", 1) for arg in Path("/proc/cmdline").read_text().split()
                   if "=" in arg)
    if (cmdline.get("root") != "/dev/vda" or cmdline.get("init") != "/init" or
            cmdline.get("strata_arm") not in {"git", "strata"}):
        raise RuntimeError("expected dedicated device-I/O VM")
    root = Path("/fixture")
    mount(b"/dev/vdb", os.fsencode(root), b"btrfs", 1024)  # MS_NOATIME
    try:
        run("chattr", "+m", root)
        stat = Path("/sys/block/vdb/stat")
        row = measure_trial(args, root, cmdline["strata_arm"], int(cmdline["strata_pair"]),
                            True, "vdb", lambda: linux_stats(stat.read_text()))
    finally:
        if libc.umount(os.fsencode(root)):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), root)
    print("STRATARESULT " + json.dumps(row), flush=True)
    libc.reboot(0x4321fedc)  # Power off this guest.


def stage_binary(root, source, destination=None):
    target = root / Path(destination or source).relative_to("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    ldd = run("ldd", source).decode()
    for dependency in re.findall(r"(?:=>\s+|^\s*)(/\S+)", ldd, re.MULTILINE):
        library = root / Path(dependency).relative_to("/")
        if not library.exists():
            library.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dependency, library)


def linux_host(args):
    result = metadata(args, "Fresh networkless QEMU/KVM Btrfs disk per arm; "
                           "/sys/block/vdb/stat (512-byte sectors); fixture syncfs")
    result["guest_kernel_sha256"] = hashlib.sha256(args.kernel.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(dir=args.parent, prefix="strata-block-vm-") as tmp:
        base = Path(tmp)
        root = base / "root"
        for directory in ("dev", "proc", "sys", "tmp", "fixture", "bench", "bin"):
            (root / directory).mkdir(parents=True)
        for executable in ("sh", "btrfs", "chattr"):
            stage_binary(root, shutil.which(executable), f"/usr/bin/{executable}")
        (root / "bin/sh").symlink_to("/usr/bin/sh")
        stage_binary(root, str(args.git), "/usr/bin/git")
        stage_binary(root, str(args.binary), "/usr/bin/strata-worktrees")
        stage_binary(root, sys.executable, "/usr/bin/python3")
        stdlib = Path(sysconfig.get_path("stdlib"))
        exclude = {"site-packages", "__pycache__", "test", "tests", "ensurepip", "idlelib"}
        for path in stdlib.rglob("*"):
            relative = path.relative_to(stdlib)
            if exclude.intersection(relative.parts) or path.suffix not in {".py", ".so"}:
                continue
            destination = root / path.relative_to("/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix == ".so":
                stage_binary(root, str(path))
            else:
                shutil.copy2(path, destination)
        for script in (Path(__file__), Path(worktree_io.__file__)):
            shutil.copy2(script, root / "bench")
        init = root / "init"
        (root / "strata-bench-vm").touch()
        init.write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/device_io.py --guest "
                        "--binary /usr/bin/strata-worktrees --output /tmp/result.json\n")
        init.chmod(0o755)
        sysdisk = base / "root.ext4"
        create_disk(sysdisk, 1 << 30, "mkfs.ext4", "-q", "-F", "-d", root)
        for pair, arm in order(args):
            disk = base / "fixture.btrfs"
            create_disk(disk, 2 << 30, "mkfs.btrfs", "-q", "-f", "-m", "dup", "-d", "single")
            try:
                vm = subprocess.run(
                    [args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host",
                     "-m", "1536", "-smp", "2", "-display", "none", "-nodefaults",
                     "-nic", "none", "-serial", "stdio", "-no-reboot", "-kernel", args.kernel,
                     "-drive", f"file={sysdisk},format=raw,if=virtio,snapshot=on",
                     "-drive", f"file={disk},format=raw,if=virtio,cache=none",
                     "-append", "root=/dev/vda rw init=/init console=ttyS0 panic=1 quiet "
                                f"strata_arm={arm} strata_pair={pair}"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120,
                    text=True, errors="replace")
                match = re.search(r"STRATARESULT (\{[^\n]+\})", vm.stdout)
                if vm.returncode or not match:
                    raise RuntimeError(vm.stdout[-4000:])
                row = json.loads(match[1])
                result["runs"].append(row)
                save(args.output, result)
                print(pair, arm, row.get("error", "complete"), flush=True)
            finally:
                disk.unlink()
    validate(result)


def create_disk(path, size, *format_args):
    with path.open("xb") as image:
        image.truncate(size)
    run(*format_args, path)


if __name__ == "__main__":
    main()
