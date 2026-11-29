"""Qualify cross-filename Rust FIDEDUPERANGE after packaged alpha.5."""
import argparse
from collections import defaultdict
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import traceback

HERE = Path(__file__).resolve().parent
GUEST = Path("/cargo-seed-kvm").exists()
sys.path[:0] = ["/bench"] if GUEST else [
    str(HERE.parent), str(HERE.parents[1]/"build-once/device"), str(HERE.parents[1]/"build-once")]
import fair_trial as prior
from inventory import sha

DISK = prior.DISK
WORKER = "/usr/bin/anton-worktrees"
LIBC = ctypes.CDLL(None, use_errno=True)


def mount_data():
    if LIBC.mount(b"/dev/vdb", os.fsencode(DISK), b"btrfs", 1024, b"compress=zstd:3"):
        raise OSError(ctypes.get_errno(), "compressed data mount")


def remount_data():
    prior.dio.flush(DISK, True)
    assert LIBC.umount(os.fsencode(DISK)) == 0
    mount_data()


def map_file(path):
    cap = 4096
    buf = bytearray(32 + 56 * cap)
    struct.pack_into("=QQIIII", buf, 0, 0, (1 << 64) - 1, 0, 0, cap, 0)
    with path.open("rb") as f:
        fcntl.ioctl(f, 0xc020660b, buf, True)
    num, = struct.unpack_from("=I", buf, 20)
    assert 0 < num < cap
    rows = [struct.unpack_from("=QQQ16xI", buf, 32 + i * 56) for i in range(num)]
    assert all(r[1] for r in rows) and rows[-1][3] & 1
    return rows


def run_guest():
    assert os.getpid() == 1
    os.environ["PATH"] = "/usr/bin:/bin"
    prior.mount("proc", "/proc", "proc")
    prior.mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        prior.mount("devtmpfs", "/dev", "devtmpfs")
    assert LIBC.mount(b"/dev/vdc", b"/corpus", b"ext4", 1, None) == 0
    mount_data()
    control = prior.control()
    remount_data()
    manifest = json.loads(Path("/corpus/inventory.json").read_text())
    arm = dict(t.split("=", 1) for t in Path("/proc/cmdline").read_text().split() if "=" in t)["arm"]
    env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "STRATA_HOME": str(DISK/"state"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "LC_ALL": "C"}
    roots = [DISK / f"tree-{i:02}" for i in range(len(manifest["groups"]))]
    master = roots[0]

    def cmd(*args, extra=None):
        return subprocess.check_output(args, env=env | (extra or {}), text=True, timeout=60).strip()

    def meter():
        process = (resource.getrusage(who) for who in
                   (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
        return prior.sample(), time.monotonic(), sum(p.ru_utime + p.ru_stime for p in process)

    def cost(before, after):
        return prior.dio.delta(before[0], after[0]) | {
            "wall_seconds": after[1] - before[1],
            "guest_process_cpu_seconds": after[2] - before[2],
        }

    allocation = {"empty": prior.used()}
    setup_start = meter()
    cmd("git", "init", "-qb", "main", master)
    (master / ".gitignore").write_text("/target/\n")
    cmd("git", "-C", master, "add", ".")
    cmd("git", "-C", master, "-c", "user.name=Fixture", "-c", "user.email=x@example.invalid",
        "commit", "-qm", "fixture")
    for root in roots[1:]:
        cmd("git", "-C", master, "worktree", "add", "-q", "--detach", root)
    records = []
    for root, group in zip(roots, manifest["groups"], strict=True):
        for rel, row in sorted(group["files"].items()):
            file = root / rel
            file.parent.mkdir(parents=True, exist_ok=True)
            with (Path("/corpus/blobs") / row["sha256"]).open("rb") as src, file.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            records.append((root, file, row))
    prior.dio.flush(DISK, True)
    setup_end = meter()
    allocation["before_maintain"] = prior.used()
    initial_inodes = {}
    compression = 0
    for _, file, row in records:
        st = file.stat()
        initial_inodes[file] = st.st_ino
        assert st.st_nlink == 1 and st.st_size == row["bytes"]
        layout = map_file(file)
        assert not any(e[3] & 0x2000 for e in layout), str(file)
        compression += int(any(e[3] & 8 for e in layout))
    assert len(set(initial_inodes.values())) == len(records)
    # Guest-only cache reset: force a durable cold starting point in both arms.
    remount_data()
    Path("/proc/sys/vm/drop_caches").write_text("3\n")
    before = meter()
    passes = []
    if arm == "alpha.5":
        cmd(WORKER, "register", master)
        for _ in range(768):
            output = json.loads(cmd(WORKER, "maintain", extra={"STRATA_CARGO_OUTPUTS": "1"}))
            cargo = output["cargo_outputs"]
            fields = ("bytes_submitted", "bytes_accepted", "bytes_skipped_mapped_shared",
                      "bytes_skipped_verified_pair", "large_different_ranges", "ioctl_calls",
                      "files_checked", "directory_operations")
            used = sum(r.get(f, 0) for r in cargo.values() for f in (
                "bytes_submitted", "bytes_skipped_mapped_shared", "bytes_skipped_verified_pair"))
            assert used <= 16 << 20
            passes.append({name: {f: r.get(f, 0) for f in fields} for name, r in cargo.items()})
            if output["status"] == "idle":
                break
        else:
            raise RuntimeError("maintenance did not finish after 768 passes")
    prior.dio.flush(DISK, True)
    drained = meter()
    remount_data()
    settled = meter()
    allocation["retained"] = prior.used()
    plan = Path("/tmp/crossfile.json")
    plan.write_text(json.dumps([str(file) for _, file, _ in records]))
    cross = []
    for chunk in (131072, 16384):
        Path("/proc/sys/vm/drop_caches").write_text("3\n")
        before_cross = meter()
        stats = json.loads(subprocess.check_output(
            ["/usr/bin/crossfile", plan, str(chunk)], env=env, text=True, timeout=420))
        prior.dio.flush(DISK, True)
        after_cross = meter()
        remount_data()
        cross.append({"chunk": chunk, "worker": stats, "cost": cost(before_cross, after_cross),
                      "settle": cost(after_cross, meter()), "retained": prior.used()})

    verified = 0
    has_shared = 0
    content_groups = defaultdict(list)
    for root, file, row in records:
        assert file.stat().st_ino == initial_inodes[file] and file.stat().st_nlink == 1
        assert sha(file) == row["sha256"], str(file)
        verified += row["bytes"]
        mapped = map_file(file)
        has_shared += int(any(e[3] & 0x2000 for e in mapped))
        content_groups[str(file.relative_to(root)), row["sha256"]].append(file)
    assert arm != "stock" or has_shared == 0
    accepted = sum(p["bytes_accepted"] for r in passes for p in r.values())
    if accepted:
        assert has_shared
    # One mutation exercises each exact multi-copy content group.
    tested = 0
    for group in content_groups.values():
        if len(group) < 2:
            continue
        target, *siblings = group
        with target.open("r+b") as f:
            old = f.read(1)
            f.seek(0)
            f.write(bytes([old[0] ^ 1]))
        assert all(sha(p) == next(k[1] for k, files in content_groups.items() if files is group)
                   for p in siblings)
        tested += 1
    assert all(cmd("git", "-C", root, "status", "--porcelain") == "" for root in roots)
    result = dict(guest_script_sha256=sha(Path(__file__)), arm=arm, cache="cold guest before maintenance", worktrees=len(roots),
                  allocation=allocation, counter_control=control, versions={"git": cmd("git","--version"),
                  "anton": cmd(WORKER,"--version"), "kernel":os.uname().release},
                  initially_encoded_files=compression, initially_shared_files=0,
                  copies=len(records), verified_logical_bytes=verified,
                  finally_shared_files=has_shared, independent_edit_groups=tested,
                  preparation=cost(setup_start, setup_end), maintenance=cost(before, drained),
                  settle=cost(drained, settled), passes=passes, accepted_logical_bytes=accepted,
                  crossfile=cross)
    print("MIXED " + json.dumps(result, separators=(",", ":")), flush=True)


def run_host():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "boot", "worker", "cross-worker", "qemu", "bios-dir", "kernel", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--scratch", type=Path, required=True)
    a = p.parse_args()
    data = json.loads(a.inventory.read_text())
    assert data["eligible_worktrees"] == 12
    result = dict(state="RUNNING", inventory_sha256=sha(a.inventory), worker_sha256=sha(a.worker),
                  script_sha256=sha(Path(__file__)), cross_worker_sha256=sha(a.cross_worker),
                  kernel_sha256=prior.sha(a.kernel), runs=[],
                  format="fresh compressed Btrfs zstd:3, noatime, data SINGLE, metadata DUP",
                  condition="cold before maintenance, guest-only remount and cache drop")
    with tempfile.TemporaryDirectory(dir=a.scratch, prefix="anton-mixed-cargo-") as tmp:
        root = Path(tmp)
        manifest_root = root/"corpus"
        blobs = manifest_root/"blobs"
        blobs.mkdir(parents=True)
        shutil.copyfile(a.inventory, manifest_root/"inventory.json")
        corpus = root/"corpus.ext4"
        for group in data["groups"]:
            for rel, row in group["files"].items():
                dest = blobs/row["sha256"]
                if dest.exists():
                    continue
                file = Path(group["root"])/rel
                with os.fdopen(os.open(file, os.O_RDONLY|os.O_NOATIME|os.O_NOFOLLOW),"rb") as src, dest.open("xb") as dst:
                    shutil.copyfileobj(src,dst,1<<20)
                assert dest.stat().st_size == row["bytes"] and sha(dest) == row["sha256"]
        payload = sum(p.stat().st_size for p in blobs.iterdir())
        print(f"staged {len(list(blobs.iterdir()))} unique payloads, {payload} bytes",flush=True)
        prior.dio.create_disk(corpus, max(256 << 20, 2*payload), "mkfs.ext4","-F","-q","-d",manifest_root)
        shutil.rmtree(manifest_root)
        boot = root/"boot.ext4"
        prior.dio.run("cp","--sparse=always",a.boot,boot)
        assert b"Inode:" in prior.dio.run("debugfs","-R","stat /cargo-seed-kvm",boot)
        init = root/"init"
        init.write_text("#!/bin/sh\nexport PATH=/usr/bin:/bin\nexec /usr/bin/python3 -B /bench/mixed.py\n")
        init.chmod(0o755)
        for op in ["mkdir /corpus","rm /init", f"write {init} /init",
                   f"write {Path(__file__).resolve()} /bench/mixed.py",
                   f"write {HERE.parent/'inventory.py'} /bench/inventory.py",
                   f"write {a.worker.resolve()} {WORKER}",
                   f"write {a.cross_worker.resolve()} /usr/bin/crossfile"]:
            prior.dio.run("debugfs","-w","-R",op,boot)
        for arm in ("alpha.5",):
            disk = root/"data.btrfs"
            prior.dio.create_disk(disk,4<<30,"mkfs.btrfs","-q","-f","-d","single","-m","dup")
            print("start",arm,flush=True)
            args = [a.qemu,"-L",a.bios_dir,"-enable-kvm","-cpu","host","-m","2560","-smp","2",
                    "-display","none","-nodefaults","-nic","none","-serial","stdio","-no-reboot",
                    "-kernel",a.kernel,"-drive",f"file={boot},if=virtio,format=raw,snapshot=on",
                    "-drive",f"file={disk},if=virtio,format=raw,cache=none",
                    "-drive",f"file={corpus},if=virtio,format=raw,readonly=on",
                    "-append",f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 arm={arm}"]
            vm = subprocess.run(args,text=True,errors="replace",capture_output=True,timeout=720)
            a.output.with_name(f"crossfile-{arm}.serial.log").write_text(vm.stdout+vm.stderr)
            match = re.search(r"^MIXED (\{[^\n]+\})",vm.stdout,re.M)
            if vm.returncode or not match:
                raise RuntimeError(vm.stdout[-6000:]+vm.stderr[-2000:])
            observed=json.loads(match[1])
            assert observed["copies"]==data["copies"] and observed["verified_logical_bytes"]==data["logical_bytes"]
            result["runs"].append(observed)
            prior.dio.save(a.output,result)
            disk.unlink()
    result["state"]="COMPLETE"
    prior.dio.save(a.output,result)


if __name__ == "__main__":
    if GUEST:
        try:
            run_guest()
        except Exception:
            traceback.print_exc()
        finally:
            LIBC.reboot(0x4321fedc)
    else:
        run_host()
