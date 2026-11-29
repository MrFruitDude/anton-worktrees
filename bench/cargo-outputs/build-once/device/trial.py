"""Stock and dependency-seed comparison on clean Btrfs KVM data disks."""
import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
import time
import traceback

HERE = Path(__file__).resolve().parent
GUEST = Path("/cargo-seed-kvm").is_file()
sys.path[:0] = ["/bench"] if GUEST else [str(HERE.parent), str(HERE.parents[2])]
import cache_trial as fixture
import device_io as dio

LIB = ctypes.CDLL(None, use_errno=True)
DISK = Path("/fixture")
CARGO = Path("/toolchain/bin/cargo")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def mount(source, target, filesystem):
    if LIB.mount(os.fsencode(source), os.fsencode(target), filesystem.encode(), 0, None):
        raise OSError(ctypes.get_errno(), f"mounting {target}")


def sample(disk="vdb"):
    return dio.linux_stats(Path(f"/sys/block/{disk}/stat").read_text())


def used():
    volume, = Path("/sys/fs/btrfs").glob("*-*-*-*-*")
    return {k: int((volume / "allocation" / k / "disk_used").read_text())
            for k in ("data", "metadata", "system")}


def control():
    file = DISK / "counter-control"
    data = os.urandom(1 << 20)
    before = sample()
    with file.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    dio.flush(DISK, True)
    written = sample()
    assert file.read_bytes() == data
    result = dict(write=dio.delta(before, written), read=dio.delta(written, sample()))
    assert result["write"]["write_bytes"] >= len(data) and result["write"]["write_ops"]
    assert result["read"]["read_bytes"] >= len(data) and result["read"]["read_ops"]
    file.unlink()
    dio.flush(DISK, True)
    return result


def extent_map(file):
    buf = bytearray(32 + 56 * 128)
    struct.pack_into("=QQIIII", buf, 0, 0, (1 << 64) - 1, 0, 0, 128, 0)
    with file.open("rb") as stream:
        fcntl.ioctl(stream, 0xc020660b, buf, True)
    count, = struct.unpack_from("=I", buf, 20)
    assert 0 < count < 128
    return [struct.unpack_from("=QQQ16xI", buf, 32 + 56 * i) for i in range(count)]


def guest():
    assert os.getpid() == 1
    os.environ["PATH"] = "/usr/bin:/bin"
    mount("proc", "/proc", "proc")
    mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        mount("devtmpfs", "/dev", "devtmpfs")
    mount("/dev/vdb", DISK, "btrfs")
    args = dict(x.split("=", 1) for x in Path("/proc/cmdline").read_text().split() if "=" in x)
    policy = args["seed_policy"]
    counter_control = control()
    assert LIB.umount(os.fsencode(DISK)) == 0
    mount("/dev/vdb", DISK, "btrfs")
    row = dict(pair=int(args["seed_pair"]), policy=policy, counter_control=counter_control,
               allocation={"empty": used()}, phases={},
               mount=next(line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                          if " /fixture " in line),
               cargo=subprocess.check_output([CARGO, "-V"], text=True).strip(),
               rustc=subprocess.check_output([CARGO.with_name("rustc"), "-Vv"], text=True).strip())
    work = DISK / "work"
    began = time.monotonic()
    before, boot_before = sample(), sample("vda")
    work.mkdir()

    def mark(name):
        dio.flush(DISK, True)
        row["phases"][name] = dio.delta(before, sample())
        row["allocation"][name] = used()

    orig_output = fixture.output
    orig_build = fixture.build
    orig_measure = fixture.measure

    def audited_output(cmd, cwd, env):
        if cmd[:2] != ["cargo", "clean"]:
            return orig_output(cmd, cwd, env)
        mark("pre_clean")
        result = {}
        for name in ("seed", "a", "b"):
            if name == "seed" and policy == "stock":
                continue
            file, = (work / name).rglob("libmemchr-*.rlib")
            result[name] = dict(inode=file.stat().st_ino, sha256=sha(file), extents=extent_map(file))
        row["artifacts"] = result
        output = orig_output(cmd, cwd, env)
        mark("post_clean")
        return output

    def audited_build(cwd, env, package=None):
        if package is None:
            return orig_build(cwd, env)
        seed_start = sample()
        result = orig_build(cwd, env, package)
        row["seed_prep_io_before_final_flush"] = dio.delta(seed_start, sample())
        return result

    def audited_measure(cmd, cwd, env):
        try:
            return orig_measure(cmd, cwd, env)
        except RuntimeError:
            if cmd[:2] != ["cargo", "build"]:
                raise
            failure = subprocess.run(
                [*filter(lambda option: option != "--message-format=json", cmd)],
                cwd=cwd, env=env, capture_output=True, text=True, timeout=60,
            )
            raise RuntimeError(failure.stderr + failure.stdout) from None

    fixture.measure = audited_measure
    fixture.output = audited_output
    fixture.build = audited_build
    row["trial"] = fixture.study(work, CARGO, Path("/registry"), policy)
    mark("end")
    row["total_block_io"] = row["phases"]["end"]
    row["boot_disk_io"] = dio.delta(boot_before, sample("vda"))
    row["sync_inclusive_wall_ms"] = round((time.monotonic() - began) * 1000, 2)
    trial = row["trial"]
    checks = trial["checks"]
    assert checks["initial_values"] == ["11 1", "11 1"]
    assert checks["after_concurrent_edits"] == checks["after_b_recheck"] == ["12 1", "13 1"]
    assert checks["b_after_rebuild"] == checks["b_runs_after_a_clean"] == "13 1"
    assert checks["initial_executable_inodes_distinct"] and checks["library_inodes_distinct"]
    assert not (work / "a/target").exists()
    artifacts = row["artifacts"]
    if policy == "seed":
        assert all(trial[t]["fresh"]["memchr"] for t in ("a", "b"))
        assert checks["seed_and_checkout_library_hash_match"]
        assert checks["seed_and_checkout_library_inodes_distinct"]
        maps = [artifacts[t]["extents"] for t in ("seed", "a", "b")]
        assert maps[0] == maps[1] == maps[2]
        assert all(extent[3] & 0x2000 for extent in maps[0])
    else:
        assert all(not trial[t]["fresh"]["memchr"] for t in ("a", "b"))
        assert artifacts["a"]["extents"] != artifacts["b"]["extents"]
    print("CARGOSEED " + json.dumps(row, separators=(",", ":")), flush=True)


def stage(root, toolchain, registry):
    for directory in ("proc", "sys", "dev", "tmp", "fixture", "bench", "usr/bin"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    (root / "bin").symlink_to("usr/bin")
    (root / "lib").symlink_to("usr/lib")
    for name in ("sh", "git", "cp", "gcc", "as", "ld", "ar"):
        dio.stage_binary(root, shutil.which(name), f"/usr/bin/{name}")
    (root / "usr/bin/cc").symlink_to("gcc")
    gcc = Path(subprocess.check_output(["gcc", "-print-libgcc-file-name"], text=True).strip()).parent
    shutil.copytree(gcc, root / gcc.relative_to("/"), symlinks=True)
    for name in ("collect2", "lto-wrapper"):
        dio.stage_binary(root, str(gcc / name))
    for pattern in ("*crt*.o", "libc.so*", "libc_nonshared.a", "ld-linux-x86-64.so.2", "libm.so*", "libmvec.so*", "libdl.*", "librt.*",
                    "libpthread.*", "libutil.*", "libgcc_s.so*", "libresolv*"):
        for path in Path("/usr/lib").glob(pattern):
            if path.is_file():
                shutil.copy2(path, root / "usr/lib" / path.name)
    dio.stage_binary(root, sys.executable, "/usr/bin/python3")
    stdlib = Path(sysconfig.get_path("stdlib"))
    skipped = {"site-packages", "__pycache__", "test", "tests", "idlelib", "ensurepip"}
    for path in stdlib.rglob("*"):
        if skipped.intersection(path.relative_to(stdlib).parts) or path.suffix not in {".so", ".py"}:
            continue
        if path.suffix == ".so":
            dio.stage_binary(root, str(path))
        else:
            dst = root / path.relative_to("/")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dst)
    shutil.copytree(toolchain, root / "toolchain", symlinks=True)
    for name in ("cargo", "rustc"):
        dio.stage_binary(root, str(toolchain / "bin" / name), f"/toolchain/bin/{name}")
    fixture.stage_cache(registry, root / "registry")
    for script in (Path(__file__), Path(fixture.__file__), Path(dio.__file__),
                   Path(dio.worktree_io.__file__)):
        shutil.copy2(script, root / "bench")
    (root / "cargo-seed-kvm").touch()
    (root / "init").write_text("#!/bin/sh\nexport PATH=/usr/bin:/bin\nexec /usr/bin/python3 -B /bench/trial.py\n")
    (root / "init").chmod(0o755)
    (root / "tmp").chmod(0o1777)


def host():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("qemu", "bios-dir", "kernel", "toolchain", "registry", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--boot-cache", type=Path)
    a = parser.parse_args()
    summary = dict(state="RUNNING", runs=[],
                   method="networkless KVM; fresh Btrfs vdb per arm; /sys/block/vdb/stat, 512-byte "
                          "sectors, syncfs; compiler, tools and offline registry input on ext4 vda",
                   scope="guest virtual-device traffic with natural cache state",
                   cargo_sha256=sha(a.toolchain / "bin/cargo"),
                   rustc_sha256=sha(a.toolchain / "bin/rustc"), kernel_sha256=sha(a.kernel),
                   runner_sha256=sha(Path(__file__)), fixture_runner_sha256=sha(Path(fixture.__file__)))
    with tempfile.TemporaryDirectory(dir=a.parent, prefix="cargo-seed-kvm-") as temp:
        work = Path(temp)
        root = work / "root"
        boot = a.boot_cache or work / "boot.ext4"
        if boot.exists():
            dio.run("debugfs", "-w", "-R", "rm /bench/trial.py", boot)
            dio.run("debugfs", "-w", "-R", f"write {Path(__file__).resolve()} /bench/trial.py", boot)
        else:
            stage(root, a.toolchain.resolve(), a.registry.resolve())
            dio.create_disk(boot, 2 << 30, "mkfs.ext4", "-q", "-F", "-d", root)
            shutil.rmtree(root)
        for pair, order in enumerate((("stock", "seed"), ("seed", "stock"))):
            for policy in order:
                disk = work / "cargo.btrfs"
                dio.create_disk(disk, 1 << 30, "mkfs.btrfs", "-q", "-f", "-m", "dup", "-d", "single")
                command = [a.qemu, "-L", a.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "2048",
                           "-smp", "2", "-display", "none", "-nodefaults", "-nic", "none",
                           "-serial", "stdio", "-no-reboot", "-kernel", a.kernel,
                           "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
                           "-drive", f"file={disk},format=raw,if=virtio,cache=none",
                           "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 "
                                      f"seed_policy={policy} seed_pair={pair}"]
                print("start", pair, policy, flush=True)
                run = subprocess.run(command, text=True, errors="replace", stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, timeout=180)
                a.output.with_name(f"{pair}-{policy}.serial.log").write_text(run.stdout)
                match = re.search(r"^CARGOSEED (\{[^\n]+\})", run.stdout, re.M)
                if not match or run.returncode:
                    raise RuntimeError(run.stdout[-7000:])
                row = json.loads(match[1])
                assert (row["pair"], row["policy"]) == (pair, policy)
                summary["runs"].append(row)
                dio.save(a.output, summary)
                disk.unlink()
    assert len(summary["runs"]) == 4
    summary["state"] = "COMPLETE"
    dio.save(a.output, summary)


if __name__ == "__main__":
    if GUEST:
        try:
            guest()
        except Exception:
            traceback.print_exc()
        finally:
            LIB.reboot(0x4321fedc)
    else:
        host()
