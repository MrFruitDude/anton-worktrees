#!/usr/bin/env python3
"""Test a quiescent Linux FUSE/OverlayFS handoff in disposable namespaces."""
import collections
from contextlib import contextmanager
import ctypes
import errno
import hashlib
import json
import mmap
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
import threading
import time


LIBC = ctypes.CDLL(None, use_errno=True)
MS_RDONLY = 1
MS_REMOUNT = 32
MNT_DETACH = 2


def command(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=90, **kwargs)


def mount_flags(path, flags):
    status = LIBC.mount(None, os.fsencode(path), None, ctypes.c_ulong(flags), None)
    return ctypes.get_errno() if status else 0


def unmount(path, flags=0):
    status = LIBC.umount2(os.fsencode(path), flags)
    return ctypes.get_errno() if status else 0


def digest(data):
    return hashlib.sha256(data).hexdigest()


def mount_id(fd):
    info = Path(f"/proc/self/fdinfo/{fd}").read_text()
    return int(next(line.split()[1] for line in info.splitlines() if line.startswith("mnt_id:")))


def path_mount_id(path):
    with path.open("rb") as handle:
        return mount_id(handle.fileno())


def archive_member(archive):
    with archive.open("rb") as handle:
        handle.seek(-24, os.SEEK_END)
        offset, _, magic = struct.unpack("<QQ8s", handle.read(24))
        assert magic == b"ANTLAB05"
        handle.seek(offset)
        items = json.loads(handle.read(archive.stat().st_size - offset - 24))["items"]
    item = next(item for item in items
                if item["path"].startswith("tree-00/target/") and 8192 <= item["bytes"] <= 1 << 20)
    return Path(item["path"])


def overlay(target, lower, layers):
    for path in (target, layers / "upper-00", layers / "work-00"):
        path.mkdir(parents=True, exist_ok=True)
    options = f"lowerdir={lower},upperdir={layers/'upper-00'},workdir={layers/'work-00'},userxattr,index=off"
    command("mount", "-t", "overlay", "overlay", "-o", options, target)


@contextmanager
def fuse(binary, arguments, mountpoint, log):
    mountpoint.mkdir()
    with log.open("wb") as errors:
        child = subprocess.Popen([binary, *arguments, "--no-open"], stdout=errors, stderr=errors)
        try:
            deadline = time.monotonic() + 15
            while not os.path.ismount(mountpoint):
                assert child.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(.01)
            yield
        finally:
            if os.path.ismount(mountpoint):
                unmount(mountpoint)
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=5)


def validate_handles(public, relative, original):
    target = public / relative
    report = {}
    with target.open("rb") as reader:
        assert unmount(public) == errno.EBUSY
        assert reader.read() == original
        report["read_fd"] = "EBUSY"

    # Write through the pinned descriptor, including after the refused transition.
    with target.open("r+b") as writer:
        assert mount_flags(public, MS_REMOUNT | MS_RDONLY) == errno.EBUSY
        assert unmount(public) == errno.EBUSY
        assert os.pwrite(writer.fileno(), b"W", 4097) == 1
        os.fsync(writer.fileno())
        report["write_fd"] = "EBUSY for readonly and unmount"

    fd = os.open(target, os.O_RDONLY)
    with mmap.mmap(fd, 0, access=mmap.ACCESS_READ, trackfd=False) as mapping:
        os.close(fd)
        assert unmount(public) == errno.EBUSY
        assert mapping[4097:4098] == b"W"
        report["readonly_mmap_closed_file"] = "EBUSY"

    fd = os.open(target, os.O_RDWR)
    with mmap.mmap(fd, 0, flags=mmap.MAP_SHARED, prot=mmap.PROT_READ | mmap.PROT_WRITE,
                   trackfd=False) as mapping:
        os.close(fd)
        assert mount_flags(public, MS_REMOUNT | MS_RDONLY) == errno.EBUSY
        assert unmount(public) == errno.EBUSY
        mapping[4098:4099] = b"M"
        mapping.flush()
        report["writable_shared_mmap_closed_file"] = "EBUSY for readonly and unmount"

    with open_cwd(public):
        assert unmount(public) == errno.EBUSY
        assert relative.read_bytes()[4097:4099] == b"WM"
        report["cwd_only"] = "EBUSY"
    return report


@contextmanager
def open_cwd(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def observe_opens(path, current, archive_bytes, stop, found, sampled):
    while not stop.is_set():
        try:
            # Every descriptor is closed before scheduling another attempt.
            with path.open("rb") as handle:
                observed = mount_id(handle.fileno())
                read = handle.read()
            name = current.get(observed, "unexpected_mount")
            found[name if read == archive_bytes else "unexpected_bytes"] += 1
        except OSError as exc:
            found[f"errno_{exc.errno}"] += 1
        sampled.set()
        time.sleep(.0002)


def verify_denied(path):
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError as exc:
        assert exc.errno == errno.EROFS
    else:
        os.close(fd)
        raise AssertionError("read-only mount accepted writer")


def migrate(root, checkpoint_mount, checkpoint, archive, member, low, public, relative, original):
    item = public / relative
    report = validate_handles(public, relative, original)
    captured = item.read_bytes()
    assert captured[4097:4099] == b"WM"
    assert captured != original
    old_id = path_mount_id(item)
    new_lower = root / "checkpoint-lower"
    sidecar = root / "checkpoint"
    expected = root / "expected.json"
    record = dict(path=str(member), before=digest(original), after=digest(captured), bytes=len(captured))

    # A failed pack before staging permits the unchanged old generation to resume writes.
    assert mount_flags(public, MS_REMOUNT | MS_RDONLY) == 0
    verify_denied(item)
    expected.write_text(json.dumps([{**record, "after": "0" * 64}]))
    failed = subprocess.run([checkpoint, "pack", archive, root / "old-layers", expected, sidecar],
                            capture_output=True, timeout=30)
    assert failed.returncode != 0 and not sidecar.exists() and path_mount_id(item) == old_id
    assert mount_flags(public, MS_REMOUNT) == 0
    with item.open("r+b") as handle:
        assert handle.read() == captured
    report["bad_checkpoint"] = "current mount resumed read/write; no sidecar published"

    reader = item.open("rb")
    try:
        assert mount_flags(public, MS_REMOUNT | MS_RDONLY) == 0
        verify_denied(item)
        assert reader.read() == captured
        expected.write_text(json.dumps([record]))
        command(checkpoint, "pack", archive, root / "old-layers", expected, sidecar,
                stdout=subprocess.DEVNULL)
        fuse_arguments = [archive, sidecar, new_lower, root / "checkpoint.sock"]
        with fuse(checkpoint_mount, fuse_arguments, new_lower, root / "checkpoint.log"):
            staged = root / "staged"
            overlay(staged, new_lower / "tree-00" / "target", root / "new-layers")
            new_id = path_mount_id(staged / relative)
            assert new_id != old_id and (staged / relative).read_bytes() == captured
            stop, sampled = threading.Event(), threading.Event()
            known = {old_id: "old", new_id: "new"}
            observations = [collections.Counter() for _ in range(4)]
            openers = [threading.Thread(target=observe_opens,
                                        args=(item, known, captured, stop, counts, sampled))
                       for counts in observations]
            try:
                for opener in openers:
                    opener.start()
                assert sampled.wait(5)
                command("mount", "--beneath", "--move", staged, public)
                assert not os.path.ismount(staged) and path_mount_id(item) == old_id
                assert unmount(public) == errno.EBUSY
                assert path_mount_id(item) == old_id
                report["staged_with_pinned_reader"] = "EBUSY; new path opens still use old generation"
                reader.close()
                started = time.monotonic()
                busy_attempts = 0
                while (status := unmount(public)) == errno.EBUSY:
                    busy_attempts += 1
                    assert time.monotonic() - started < 10, "active openers prevented handoff"
                    time.sleep(.0005)
                assert status == 0
                assert path_mount_id(item) == new_id and item.read_bytes() == captured
                deadline = time.monotonic() + 5
                while not any(counts["new"] for counts in observations):
                    assert time.monotonic() < deadline
                    time.sleep(.001)
            finally:
                stop.set()
                for opener in openers:
                    opener.join(timeout=5)
                    assert not opener.is_alive()
                reader.close()
            found = sum(observations, collections.Counter())
            assert found["old"] and found["new"] and set(found) == {"old", "new"}, found
            report["racing_openers"] = dict(found)
            report["final_busy_retries"] = busy_attempts

            assert not any(p.is_file() for p in (root / "new-layers" / "upper-00").rglob("*"))
            with item.open("r+b") as writer:
                assert os.pwrite(writer.fileno(), b"R", 4099) == 1
                os.fsync(writer.fileno())
            assert item.read_bytes()[4097:4100] == b"WMR"
            assert (new_lower / member).read_bytes() == captured
            assert (root / "old-layers" / "upper-00" / relative).read_bytes() == captured
            assert (low / member).read_bytes() == original
            assert unmount(public) == 0
            report["write_after_cutover"] = "fresh upper; old upper and both lowers unchanged"
        return report
    finally:
        reader.close()


def controls(root, low, relative, original):
    raw = b"underlying directory"
    # The lazy-unmount control is deliberately disposable. Release all handles
    # before cleaning up the fixture, and never apply this to the real handoff.
    public = root / "unsafe"
    (public / relative).parent.mkdir(parents=True)
    (public / relative).write_bytes(raw)
    overlay(public, low, root / "unsafe-layers")
    with (public / relative).open("r+b") as writer:
        assert unmount(public, MNT_DETACH) == 0
        assert (public / relative).read_bytes() == raw
        assert os.pread(writer.fileno(), len(original), 0) == original
        assert os.pwrite(writer.fileno(), b"X", 0) == 1
        assert os.pread(writer.fileno(), 1, 0) == b"X"
        assert (public / relative).read_bytes() == raw

    # An independent, private mount namespace retains its cloned mount.
    # The child's cwd pins its clone without pinning the supervisor mount.
    overlay(public, low, root / "clone-layers")
    marker = "namespace-marker"
    (public / marker).write_bytes(b"old generation")
    clone = r"""
import os, sys
os.chdir(sys.argv[1])
print('ready', flush=True)
assert sys.stdin.readline() == 'continue\n'
with open(sys.argv[2], 'rb') as source:
    print(source.read(4).hex(), flush=True)
"""
    child = subprocess.Popen(["unshare", "--mount", "--propagation", "private",
                              sys.executable, "-c", clone, public, marker],
                             text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert child.stdout.readline().strip() == "ready"
        assert unmount(public) == 0
        assert (public / relative).read_bytes() == raw
        assert not (public / marker).exists()
        assert child.communicate("continue\n", timeout=20)[0].strip() == b"old ".hex()
        assert child.returncode == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    return {"lazy_unmount": "old writable descriptor and new raw opens diverged",
            "private_namespace_clone": "parent unmounted normally while child retained old cwd and data"}


def inner(root, archive, binaries, original_mount_ns, original_user_ns):
    assert os.readlink("/proc/self/ns/mnt") != original_mount_ns
    assert os.readlink("/proc/self/ns/user") != original_user_ns
    assert os.getuid() == 0
    command("mount", "--make-rprivate", "/")
    member = archive_member(archive)
    relative = member.relative_to("tree-00/target")
    low = root / "base-lower"
    public = root / "public"
    public_file = public / relative
    public_file.parent.mkdir(parents=True)
    public_file.write_bytes(b"must not reach uncontrolled underlying directory")
    arguments = [archive, low, root / "base.sock"]
    with fuse(binaries / "mount-base", arguments, low, root / "base.log"):
        original = (low / member).read_bytes()
        overlay(public, low / "tree-00" / "target", root / "old-layers")
        observations = migrate(root, binaries / "mount-checkpoint", binaries / "checkpoint",
                               archive, member, low, public, relative, original)
        assert public_file.read_bytes() == b"must not reach uncontrolled underlying directory"
        observations.update(controls(root, low / "tree-00" / "target", relative, original))

    print(json.dumps({"kernel": platform.release(), "artifact": str(member),
                      "artifact_bytes": len(original), **observations}, indent=2))


def main():
    if not __debug__ or sys.version_info < (3, 13):
        sys.exit("requires Python 3.13+ with assertions enabled")
    if len(sys.argv) == 7 and sys.argv[1] == "--inner":
        inner(*(Path(arg) for arg in sys.argv[2:5]), *sys.argv[5:7])
        return
    if len(sys.argv) != 3:
        sys.exit("usage: python3 probe.py V5_ARCHIVE BIN_DIRECTORY")
    archive, binaries = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
    namespaces = [os.readlink(f"/proc/self/ns/{name}") for name in ("mnt", "user")]
    with tempfile.TemporaryDirectory(prefix="anton-handoff-") as temporary:
        command("unshare", "--user", "--map-root-user", "--mount", "--propagation", "private",
                "--", sys.executable, Path(__file__).resolve(), "--inner", temporary, archive,
                binaries, *namespaces)


if __name__ == "__main__":
    main()
