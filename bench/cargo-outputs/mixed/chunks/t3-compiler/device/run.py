"""Measure compiler I/O on fresh private virtio disks in networkless rootless KVM guests."""

import argparse
import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import random
import re
import resource
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback

KEYS = ("read_bytes", "read_ops", "write_bytes", "write_ops")
GUEST = os.getpid() == 1
ROOT = Path("/fixture")
CORPUS = Path("/corpus")
TOOLCHAIN = Path("/toolchain-199")
LIBC = ctypes.CDLL(None, use_errno=True)
RELATIVE = Path("target/release/deps/libzerocopy-b3fd1b6cf1382ff7.rlib")
CONTENT = "289de6d3c59af546664ff84c12f05e6f13d21fefd8b6b0f3b5c2af53d7a62be3"
SOURCE = 'use zerocopy::IntoBytes; fn main(){println!("{}",[98u8,99].as_bytes()[0]);}\n'


def command(*argv, **kwargs):
    result = subprocess.run(argv, capture_output=True, timeout=120, **kwargs)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace") or result.stdout.decode(errors="replace"))
    return result.stdout


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checked(code):
    if code != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def mount(source, target, kind, flags=0, options=None):
    data = None if options is None else os.fsencode(options)
    checked(LIBC.mount(os.fsencode(source), os.fsencode(target), kind.encode(), ctypes.c_ulong(flags), data))


def umount(target):
    checked(LIBC.umount(os.fsencode(target)))


def sync_fixture():
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        checked(LIBC.syncfs(fd))
    finally:
        os.close(fd)


def snapshot():
    result = {}
    for name in ("vdb", "vdc"):
        fields = [int(part) for part in Path(f"/sys/block/{name}/stat").read_text().split()]
        result[name] = dict(zip(KEYS, (fields[2] * 512, fields[0], fields[6] * 512, fields[4])))
    return result


def measure(action, flush=True):
    start = snapshot()
    cpu_start = process_cpu()
    clock = time.monotonic()
    result = action()
    if flush:
        sync_fixture()
    end = snapshot()
    return result, dict(wall_s=time.monotonic() - clock,
                        cpu_s=cpu_delta(cpu_start, process_cpu()),
                        io={device: {key: end[device][key] - row[key] for key in KEYS}
                            for device, row in start.items()})


def cpu_delta(before, after):
    return {key: after[key] - value for key, value in before.items()}


def process_cpu():
    own = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(supervisor_user=own.ru_utime, supervisor_system=own.ru_stime,
                waited_children_user=children.ru_utime, waited_children_system=children.ru_stime)


def daemon_cpu(state):
    process, _, _ = state
    fields = Path(f"/proc/{process.pid}/stat").read_text().rsplit(")", 1)[1].split()
    ticks = os.sysconf("SC_CLK_TCK")
    return dict(user=int(fields[11]) / ticks, system=int(fields[12]) / ticks)


def evict(path):
    with path.open("rb") as fd:
        os.posix_fadvise(fd.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        length = fd.seek(0, os.SEEK_END)
        pages = (length + mmap.PAGESIZE - 1) // mmap.PAGESIZE
        resident = (ctypes.c_ubyte * pages)()
        LIBC.mmap.restype = ctypes.c_void_p
        region = LIBC.mmap(None, ctypes.c_size_t(length), 0, 2, fd.fileno(), 0)
        if region == ctypes.c_void_p(-1).value:
            checked(-1)
        try:
            checked(LIBC.mincore(ctypes.c_void_p(region), ctypes.c_size_t(length), resident))
            return sum(value & 1 for value in resident)
        finally:
            checked(LIBC.munmap(ctypes.c_void_p(region), ctypes.c_size_t(length)))


def control():
    probe = ROOT / "control"
    data = random.Random(250).randbytes(1 << 20)
    _, write = measure(lambda: probe.write_bytes(data))
    resident = evict(probe)
    observed, read = measure(probe.read_bytes)
    assert not resident and observed == data
    assert write["io"]["vdb"]["write_bytes"] >= len(data) and write["io"]["vdb"]["write_ops"] > 0
    assert read["io"]["vdb"]["read_bytes"] >= len(data) and read["io"]["vdb"]["read_ops"] > 0
    probe.unlink()
    sync_fixture()
    return dict(bytes=len(data), resident_pages_before_read=resident, read=read, write=write)


def telemetry(endpoint):
    import socket
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(str(endpoint))
        with client.makefile() as stream:
            return json.load(stream)


def start_lower(backing, name):
    lower = Path(f"/tmp/{name}")
    lower.mkdir()
    sock = lower.with_suffix(".sock")
    log = lower.with_suffix(".log")
    env = os.environ | {"LD_LIBRARY_PATH": "/corpus/tools/lib"}
    with log.open("wb") as out:
        daemon = subprocess.Popen([CORPUS / "tools/anton-checkpoint-mount", backing / "base.anton",
                                   backing / "empty.side", lower, sock, "--no-open"],
                                  stdout=out, stderr=out, env=env)
    until = time.monotonic() + 10
    while not os.path.ismount(lower):
        if daemon.poll() is not None or time.monotonic() >= until:
            daemon.kill() if daemon.poll() is None else None
            raise RuntimeError(log.read_text())
        time.sleep(0.005)
    return daemon, lower, sock


def stop_lower(state):
    daemon, lower, _ = state
    umount(lower)
    assert daemon.wait(timeout=10) == 0


def compiler(target, output):
    artifact = target / RELATIVE.relative_to("target")
    return command(TOOLCHAIN / "bin/rustc", "/tmp/consumer.rs", "--edition=2021", "--extern",
                   f"zerocopy={artifact}", "-L", f"dependency={artifact.parent}", "-o", output)


def train(profile):
    state = start_lower(CORPUS, "training")
    _, lower, _ = state
    try:
        target = lower / "tree-00/target"
        compiler(target, "/tmp/training-consumer")
        assert command("/tmp/training-consumer") == b"98\n"
        profile.write_bytes(command(CORPUS / "tools/anton-working-set-study", "scan", target, CONTENT))
        decoded = json.loads(profile.read_bytes())
        assert decoded["files"] and decoded["files"][0]["path"] == str(RELATIVE.relative_to("target"))
        return sum(length for row in decoded["files"] for _, length in row["spans"])
    finally:
        stop_lower(state)


def copy_payload(arm, tree):
    (tree / "target").mkdir(parents=True)
    if arm == "native":
        target = tree / RELATIVE
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(CORPUS / "native.ri", target)
        os.chmod(target, 0o644)
        os.utime(target, ns=(0, 0))
    else:
        for path in ("base.anton", "empty.side"):
            shutil.copyfile(CORPUS / path, ROOT / path)
        (ROOT / "upper").mkdir()
        (ROOT / "work").mkdir()


def load_overlay():
    fd = os.open(CORPUS / "tools/overlay.ko", os.O_RDONLY)
    try:
        checked(LIBC.syscall(313, fd, b"", 0))  # Linux x86-64 finit_module
    finally:
        os.close(fd)


def guest():
    os.environ["PATH"] = "/usr/bin:/bin"
    for source, target, kind in (("proc", "/proc", "proc"), ("sysfs", "/sys", "sysfs"),
                                 ("devtmpfs", "/dev", "devtmpfs")):
        if not os.path.ismount(target):
            mount(source, target, kind)
    cmdline = dict(value.split("=", 1) for value in Path("/proc/cmdline").read_text().split() if "=" in value)
    arm = cmdline["compiler_arm"]
    assert arm in ("native", "mounted", "primed", "mounted-reclaimed", "primed-reclaimed")
    Path("/tmp/consumer.rs").write_text(SOURCE)
    mount("/dev/vdc", CORPUS, "ext4", 1025)  # RDONLY | NOATIME
    mount("/dev/vdb", ROOT, "ext4", 1024)
    TOOLCHAIN.mkdir()
    mount("/dev/vdd", TOOLCHAIN, "ext4", 1025)
    try:
        version = command(TOOLCHAIN / "bin/rustc", "--version").decode().strip()
        assert version.startswith("rustc 1.99.1 ")
        result = dict(arm=arm, control=control(), rustc=version)
        profile = Path("/tmp/profile.json")
        if arm.startswith("primed"):
            result["profile_bytes"], result["training"] = measure(lambda: train(profile))
        tree = ROOT / "worktree"
        _, result["provision"] = measure(lambda: copy_payload(arm, tree))
        target = tree / "target"
        artifact_file = tree / RELATIVE
        artifact_backing = artifact_file if arm == "native" else ROOT / "base.anton"
        result["backing_resident_before_start"] = evict(artifact_backing)
        assert result["backing_resident_before_start"] == 0
        state = None
        try:
            if arm != "native":
                _, result["overlay_driver"] = measure(load_overlay)
                def start_overlay():
                    opened = start_lower(ROOT, "trial")
                    try:
                        _, lower, _ = opened
                        options = f"lowerdir={lower}/tree-00/target,upperdir={ROOT}/upper,workdir={ROOT}/work,index=off"
                        mount("overlay", target, "overlay", 1024, options)
                    except BaseException:
                        stop_lower(opened)
                        raise
                    return opened
                state, result["mount"] = measure(start_overlay)
                fuse_cpu = daemon_cpu(state)
                result["mount"]["fuse_daemon_cpu_s"] = fuse_cpu
                if arm.endswith("reclaimed"):
                    result["backing_resident_after_reclaim"] = evict(artifact_backing)
                    assert result["backing_resident_after_reclaim"] == 0
            if arm.startswith("primed"):
                _, lower, _ = state
                warmed, result["prewarm"] = measure(lambda: command(
                    CORPUS / "tools/anton-working-set-study", "warm-exact",
                    lower / "tree-00/target", CONTENT, profile))
                assert int(warmed) == result["profile_bytes"]
                following = daemon_cpu(state)
                result["prewarm"]["fuse_daemon_cpu_s"] = cpu_delta(fuse_cpu, following)
                fuse_cpu = following
            before_fuse = telemetry(state[2]) if state else None
            output = ROOT / "consumer"
            _, result["compile_link"] = measure(lambda: compiler(target, output))
            if before_fuse is not None:
                after = telemetry(state[2])
                result["compiler_fuse"] = {key: after[key] - before for key, before in before_fuse.items()}
                assert result["compiler_fuse"]["decode_errors"] == 0
                result["compile_link"]["fuse_daemon_cpu_s"] = cpu_delta(fuse_cpu, daemon_cpu(state))
            stdout, result["execute"] = measure(lambda: command(output))
            assert stdout == b"98\n"
            result["executable_sha256"] = sha(output)
            result["stdout"] = stdout.decode().strip()
            info = artifact_file.stat()
            result["verified_artifact"] = dict(size=info.st_size, sha256=sha(artifact_file),
                                                mode=stat.S_IMODE(info.st_mode), uid=info.st_uid,
                                                gid=info.st_gid, mtime_ns=info.st_mtime_ns)
            assert result["verified_artifact"] == dict(size=15_778_882, sha256=CONTENT, mode=0o644,
                                                      uid=0, gid=0, mtime_ns=0)
            phases = [name for name in ("training", "provision", "overlay_driver", "mount",
                                         "prewarm", "compile_link", "execute") if name in result]
            result["whole_path"] = dict(phases=phases, io={device: {
                key: sum(result[phase]["io"][device][key] for phase in phases) for key in KEYS
            } for device in ("vdb", "vdc")})
        finally:
            if state is not None:
                umount(target)
                stop_lower(state)
    finally:
        umount(ROOT)
        umount(CORPUS)
        umount(TOOLCHAIN)
    print("COMPILER_DEVICE " + json.dumps(result), flush=True)


def disk(path, size, *args):
    with path.open("xb") as out:
        out.truncate(size)
    command("mkfs.ext4", "-q", "-F", "-E", "lazy_itable_init=0,lazy_journal_init=0", *args, path)


def toolchain_image(root, rustc):
    bundle = root / "rust"
    (bundle / "bin").mkdir(parents=True)
    (bundle / "lib/rustlib").mkdir(parents=True)
    shutil.copy2(rustc, bundle / "bin/rustc")
    source = rustc.parent.parent / "lib"
    for library in source.glob("*.so*"):
        if library.is_file():
            shutil.copy2(library, bundle / "lib" / library.name)
    arch = "x86_64-unknown-linux-gnu"
    shutil.copytree(source / "rustlib" / arch, bundle / "lib/rustlib" / arch)
    image = root / "toolchain.ext4"
    disk(image, 768 << 20, "-d", bundle)
    shutil.rmtree(bundle)
    return image


def host_image(action, result):
    started = time.monotonic()
    action()
    return dict(wall_s=time.monotonic() - started, logical_bytes=result.stat().st_size,
                allocated_bytes=result.stat().st_blocks * 512)


def host():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("artifact", "archive-cli", "bin-dir", "boot", "kernel", "overlay-module", "qemu", "bios-dir", "scratch", "output", "rustc"):
        parser.add_argument("--" + key, type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--arms", nargs="+", default=["native", "mounted", "primed", "mounted-reclaimed", "primed-reclaimed"])
    args = parser.parse_args()
    assert not args.output.exists() and sha(args.artifact) == CONTENT
    with tempfile.TemporaryDirectory(prefix="compiler-vm-", dir=args.scratch) as tmp:
        root = Path(tmp)
        os.environ["TMPDIR"] = tmp
        corpus = root / "corpus"
        sources = root / "tree"
        (sources / RELATIVE).parent.mkdir(parents=True)
        corpus.mkdir()
        shutil.copyfile(args.artifact, sources / RELATIVE)
        shutil.copyfile(args.artifact, corpus / "native.ri")
        record = {"bytes": (sources / RELATIVE).stat().st_size, "sha256": CONTENT}
        inventory = root / "inventory.json"
        inventory.write_text(json.dumps({"groups": [{"root": str(sources), "files": {str(RELATIVE): record}}]}))
        archive = corpus / "base.anton"
        writer = json.loads(command(args.archive_cli, "create-indexed", inventory, archive))
        layers = root / "empty-layers"
        layers.mkdir()
        empty = root / "empty.json"
        empty.write_text("[]")
        command(args.bin_dir / "anton-checkpoint", "pack-metadata", archive, layers, empty, corpus / "empty.side")
        tools = corpus / "tools"
        (tools / "lib").mkdir(parents=True)
        for name in ("anton-checkpoint-mount", "anton-working-set-study"):
            executable = args.bin_dir / name
            shutil.copy2(executable, tools / name)
            # Reuse the guest's existing glibc. The checkpoint mount also links system zstd.
            for dependency in re.findall(r"=> (/\S+)", command("ldd", executable).decode()):
                if Path(dependency).name.startswith(("libzstd", "libgcc_s")):
                    shutil.copyfile(dependency, tools / "lib" / Path(dependency).name)
        (tools / "overlay.ko").write_bytes(command("zstd", "-qdc", args.overlay_module))
        source_disk = root / "corpus.ext4"
        image_prep = dict(corpus=host_image(lambda: disk(source_disk, 192 << 20, "-d", corpus), source_disk))
        toolchain = root / "toolchain.ext4"
        image_prep["rust_toolchain"] = host_image(lambda: toolchain_image(root, args.rustc), toolchain)
        boot = root / "boot.ext4"
        image_prep["boot_copy"] = host_image(lambda: command("cp", "--sparse=always", args.boot, boot), boot)
        init = root / "init"
        init.write_text("#!/bin/sh\nexport PATH=/usr/bin:/bin\nexec /usr/bin/python3 -B /bench/compiler-device.py\n")
        init.chmod(0o755)
        for op in ("mkdir /corpus", "rm /init", f"write {init} /init",
                   f"write {Path(__file__).resolve()} /bench/compiler-device.py"):
            command("debugfs", "-w", "-R", op, boot)
        report = dict(state="running", source=CONTENT, archive_sha256=sha(archive),
                      archive_bytes=archive.stat().st_size, writer=writer, host_images=image_prep,
                      arm_order=args.arms, qemu=command(args.qemu, "--version").decode().splitlines()[0],
                      kernel_sha256=sha(args.kernel), boot_sha256=sha(args.boot),
                      rustc_sha256=sha(args.rustc),
                      binary_sha256={name: sha(args.bin_dir / name) for name in
                                     ("anton-checkpoint", "anton-checkpoint-mount", "anton-working-set-study")},
                      runner_sha256=sha(Path(__file__)), runs=[])
        for arm in args.arms:
            fixture = root / "fixture.ext4"
            formatting = host_image(lambda: disk(fixture, 256 << 20), fixture)
            process = subprocess.run([
                args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "2048", "-smp", "2",
                "-display", "none", "-nodefaults", "-nic", "none", "-serial", "stdio", "-no-reboot",
                "-kernel", args.kernel, "-drive", f"file={boot},if=virtio,format=raw,snapshot=on",
                "-drive", f"file={fixture},if=virtio,format=raw,cache=none",
                "-drive", f"file={source_disk},if=virtio,format=raw,readonly=on,cache=none",
                "-drive", f"file={toolchain},if=virtio,format=raw,readonly=on,cache=none",
                "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 compiler_arm={arm}"],
                capture_output=True, text=True, errors="replace", timeout=100)
            match = re.search(r"^COMPILER_DEVICE (\{[^\n]+\})", process.stdout, re.M)
            if process.returncode or not match:
                raise RuntimeError(f"{arm} failed: {process.stdout[-5500:]}\n{process.stderr[-1100:]}")
            row = json.loads(match[1])
            row["host_fixture_image"] = formatting
            report["runs"].append(row)
            fixture.unlink()
            args.output.write_text(json.dumps(report, indent=2) + "\n")
            print(arm, "verified", flush=True)
        assert len({row["executable_sha256"] for row in report["runs"]}) == 1
    report.update(state="complete", scratch_removed=not root.exists())
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    if GUEST:
        try:
            guest()
        except Exception:
            traceback.print_exc()
        finally:
            LIBC.reboot(0x4321fedc)
    else:
        host()
