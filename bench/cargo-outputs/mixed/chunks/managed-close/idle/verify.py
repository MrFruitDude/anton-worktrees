"""Measure idle close on the recorded archive and exercise guarded fallback."""

import argparse
from contextlib import ExitStack, contextmanager
import ctypes
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import resource
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
CHUNKS = HERE.parents[1]
fixture = runpy.run_path(str(CHUNKS / "managed-close/native-fallback/verify.py"))
run, digest = fixture["run"], fixture["digest"]
ARCHIVE = "07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853"


def measure(executable, store):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    clock = time.monotonic_ns()
    with tempfile.TemporaryFile(dir=store.parent) as out, tempfile.TemporaryFile(dir=store.parent) as error:
        child = subprocess.Popen([executable, "advance", store], stdout=out, stderr=error)
        # Read the completed child's kernel counters before wait reaps it.
        os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        finished = time.monotonic_ns()
        process_io = {name: int(value) for name, value in (
            row.split(":") for row in Path(f"/proc/{child.pid}/io").read_text().splitlines())}
        status = child.wait(timeout=10)
        out.seek(0)
        error.seek(0)
        result = json.loads(out.read()) if status == 0 else {}
        diagnostic = error.read().decode().replace(str(store.parent), "<scratch>").strip().splitlines()
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(exit_code=status, outcome=result.get("outcome"),
                fast=result.get("capture", {}).get("idle_fast_path", False),
                process_io=process_io, wall_ms=(finished - clock) / 1e6,
                user_cpu_ms=(used.ru_utime - before.ru_utime) * 1000,
                system_cpu_ms=(used.ru_stime - before.ru_stime) * 1000,
                diagnostic=diagnostic[0] if diagnostic else None)


def cache(path, cold):
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    with path.open("rb") as file:
        if cold:
            os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        else:
            assert hashlib.file_digest(file, "sha256").hexdigest() == ARCHIVE
        size = file.seek(0, os.SEEK_END)
        pages = (size + mmap.PAGESIZE - 1) // mmap.PAGESIZE
        table = (ctypes.c_ubyte * pages)()
        address = libc.mmap(None, ctypes.c_size_t(size), 0, 2, file.fileno(), 0)
        assert address != ctypes.c_void_p(-1).value
        try:
            assert libc.mincore(ctypes.c_void_p(address), ctypes.c_size_t(size), table) == 0
            resident = sum(value & 1 for value in table)
            assert resident == (0 if cold else pages), resident
            return resident
        finally:
            assert libc.munmap(ctypes.c_void_p(address), ctypes.c_size_t(size)) == 0


@contextmanager
def view(root, binary, args, label):
    lower, endpoint = root / "lower", root / f"{label}.sock"
    lower.mkdir(exist_ok=True)
    with (root / "fuse.log").open("wb") as log:
        daemon = subprocess.Popen([binary, *args, lower, endpoint, "--no-open"], stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 10
        while not os.path.ismount(lower):
            if daemon.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError((root / "fuse.log").read_text())
            time.sleep(0.01)
        yield lower
    finally:
        if os.path.ismount(lower):
            run("umount", lower)
        try:
            daemon.wait(timeout=5)
        except subprocess.TimeoutExpired:
            daemon.kill()
            daemon.wait(timeout=5)
    assert daemon.returncode == 0


def prepare(root, archive, writer, packer):
    rows = [json.loads(line) for line in run(writer, "list", archive).splitlines()]
    ordinal = sorted({row["path"].split("/")[0] for row in rows})
    assert len(ordinal) == 12
    def relative(row):
        return row["path"].split("/", 1)[1]
    first = next(row for row in rows if row["path"].startswith("tree-00/") and
                 any(relative(peer) == relative(row) and peer["sha256"] != row["sha256"] for peer in rows))
    peer = next(row for row in rows if relative(row) == relative(first) and row["sha256"] != first["sha256"])
    artifact = Path(relative(first))
    editing = root / "initial/upper-00" / artifact.relative_to("target")
    editing.parent.mkdir(parents=True)
    run(writer, "extract", archive, peer["path"], editing)
    os.utime(editing, ns=(0, 0))
    editing.chmod(0o640)
    expected = root / "expected.json"
    expected.write_text(json.dumps([dict(path=first["path"], before=first["sha256"], after=peer["sha256"],
                                        bytes=first["bytes"], after_bytes=peer["bytes"])]))
    prior = root / "prior.side"
    packed = json.loads(run(packer, "pack-metadata", archive, root / "initial", expected, prior))
    assert packed["peer_files"] == 1 and packed["sidecar_version"] == 5
    return prior, ordinal, artifact, peer["sha256"]


def bootstrap(root, record, binary, *, name):
    archive, prior, trees = record
    store, layers = root / name, root / f"{name}-layers"
    store.mkdir(mode=0o700)
    layers.mkdir(mode=0o700)
    for tree in trees:
        index = tree.removeprefix("tree-")
        upper = layers / f"upper-{index}"
        upper.mkdir()
        upper.chmod(0o755)
        os.utime(upper, ns=(0, 0))
        (layers / f"work-{index}").mkdir()
    receipt = json.loads(run(binary, "close", archive, prior, layers, store / "first"))
    assert receipt["outcome"] == "unchanged"
    (store / "current").symlink_to("first")
    return store, layers, receipt


def idle_mounted(root, archive, mount, store, layers, artifact, expected, label):
    path = root / "target"
    path.mkdir(exist_ok=True)
    with view(root, mount, ["--generation", store / "current"], label) as lower, ExitStack() as stack:
        fixture["overlay"](stack, layers, path, lower, 0)
        assert digest(path / artifact.relative_to("target")) == expected


def metadata_sidecar_control(args):
    root = args.working / "metadata-control"
    archive, metadata, prior = (root / name for name in ("base.anton", "base-metadata", "prior.side"))
    run(args.baseline, "pack-metadata", archive, root / "prior-layers", root / "expected.json", prior)
    store, layers = root / "store", root / "layers"
    store.mkdir(mode=0o700)
    layers.mkdir(mode=0o700)
    for tree in range(2):
        upper = layers / f"upper-{tree:02}"
        upper.mkdir()
        info = (root / f"view-{tree:02}/target").stat()
        upper.chmod(info.st_mode & 0o777)
        os.utime(upper, ns=(info.st_atime_ns, info.st_mtime_ns))
        (layers / f"work-{tree:02}").mkdir()
    receipt = json.loads(run(args.candidate, "close", archive, prior, layers, store / "first",
                             "--base-metadata", metadata))
    assert receipt["idle_proof"] and receipt["base_metadata"]
    (store / "current").symlink_to("first")
    valid = measure(args.candidate, store)
    assert valid["fast"]
    original = metadata.read_bytes()
    damage = bytearray(original)
    damage[80] ^= 1
    metadata.write_bytes(damage)
    refused = measure(args.candidate, store)
    assert refused["exit_code"] and not refused["fast"] and "checksum" in refused["diagnostic"]
    metadata.write_bytes(original)
    assert measure(args.candidate, store)["fast"]
    assert (store / "current").readlink() == Path("first")
    return dict(valid=valid, corrupt_same_trailer=refused)


def trial(args):
    root, archive = args.working, args.working / "base.anton"
    prior, trees, artifact, inherited = prepare(root, archive, args.writer, args.baseline)
    record = archive, prior, trees
    base, old_upper, legacy = bootstrap(root, record, args.baseline, name="baseline")
    fast, upper, proof = bootstrap(root, record, args.candidate, name="candidate")
    assert legacy.get("idle_proof") is None and len(proof["idle_proof"]["roots"]) == 12
    idle_mounted(root, archive, args.mount, base, old_upper, artifact, inherited, "baseline-idle")
    idle_mounted(root, archive, args.mount, fast, upper, artifact, inherited, "candidate-idle")
    snapshots = {folder: [(p.name, p.lstat().st_ino) for p in sorted(folder.iterdir())]
                 for folder in (base, fast, old_upper, upper)}
    samples = []
    for cold in (True, False):
        for pair in range(args.pairs):
            arms = [(args.baseline, base, False), (args.candidate, fast, True)]
            for k in (arms if pair % 2 == 0 else reversed(arms)):
                tool, folder, shortcut = k
                resident = cache(archive, cold)
                row = measure(tool, folder)
                assert row["outcome"] == "unchanged" and row["fast"] == shortcut, row
                assert folder.joinpath("current").readlink() == Path("first")
                samples.append(row | dict(cache="cold" if cold else "warm", arm="fast" if shortcut else "ordinary",
                                          pair=pair, archive_pages_resident_before=resident))
    assert all([(p.name, p.lstat().st_ino) for p in sorted(folder.iterdir())] == baseline
               for folder, baseline in snapshots.items())

    controls = {}
    controls["pre_proof_receipt"] = measure(args.candidate, base)
    assert controls["pre_proof_receipt"]["outcome"] == "unchanged" and not controls["pre_proof_receipt"]["fast"]
    fd = os.open(upper, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        controls["held_lock"] = measure(args.candidate, fast)
        assert controls["held_lock"]["exit_code"] and "lock" in controls["held_lock"]["diagnostic"]
    finally:
        os.close(fd)
    path = root / "target"
    with view(root, args.mount, [archive, prior], "active-other") as lower, ExitStack() as stack:
        fixture["overlay"](stack, upper, path, lower, 0)
        controls["unleased_active_overlay"] = measure(args.candidate, fast)
        assert controls["unleased_active_overlay"]["exit_code"]
        assert "overlay" in controls["unleased_active_overlay"]["diagnostic"].lower()
    with view(root, args.mount, ["--generation", fast / "current"], "leased-active"):
        controls["generation_mount_lease"] = measure(args.candidate, fast)
        assert controls["generation_mount_lease"]["exit_code"] and "lock" in controls["generation_mount_lease"]["diagnostic"]

    top = upper / "upper-00"
    info = top.stat()
    (top / "new-file").write_bytes(b"new native payload")
    os.utime(top, ns=(info.st_atime_ns, info.st_mtime_ns))
    controls["new_payload"] = measure(args.candidate, fast)
    assert controls["new_payload"]["outcome"] == "retained" and not controls["new_payload"]["fast"]
    assert (top / "new-file").read_bytes() == b"new native payload"
    (top / "new-file").unlink()
    os.utime(top, ns=(info.st_atime_ns, info.st_mtime_ns))
    (top / "new-directory").mkdir()
    os.utime(top, ns=(info.st_atime_ns, info.st_mtime_ns))
    controls["new_empty_directory"] = measure(args.candidate, fast)
    assert controls["new_empty_directory"]["outcome"] == "retained" and not controls["new_empty_directory"]["fast"]
    (top / "new-directory").rmdir()
    os.utime(top, ns=(info.st_atime_ns, info.st_mtime_ns))
    top.chmod(0o750)
    controls["empty_upper_mode_change"] = measure(args.candidate, fast)
    assert controls["empty_upper_mode_change"]["outcome"] == "retained" and not controls["empty_upper_mode_change"]["fast"]
    top.chmod(0o755)
    os.utime(top, ns=(info.st_atime_ns, info.st_mtime_ns + 1))
    controls["empty_upper_mtime_change"] = measure(args.candidate, fast)
    assert controls["empty_upper_mtime_change"]["outcome"] == "retained" and not controls["empty_upper_mtime_change"]["fast"]
    os.utime(top, ns=(info.st_atime_ns, info.st_mtime_ns))

    side_info = prior.stat()
    with prior.open("r+b") as file:
        file.seek(100)
        byte = file.read(1)[0]
        file.seek(100)
        file.write(bytes([byte ^ 1]))
    controls["corrupt_prior_same_trailer"] = measure(args.candidate, fast)
    assert controls["corrupt_prior_same_trailer"]["exit_code"] and "checksum" in controls["corrupt_prior_same_trailer"]["diagnostic"]
    with prior.open("r+b") as file:
        file.seek(100)
        file.write(bytes([byte]))
    os.utime(prior, ns=(side_info.st_atime_ns, side_info.st_mtime_ns))
    assert measure(args.candidate, fast)["fast"]

    info = archive.stat()
    with archive.open("r+b") as file:
        file.seek(-24, os.SEEK_END)
        index = struct.unpack("<QQ8s", file.read())[0]
        file.seek(index - 1)
        original = file.read(1)[0]
        file.seek(index - 1)
        file.write(bytes([original ^ 1]))
    os.utime(archive, ns=(info.st_atime_ns, info.st_mtime_ns))
    controls["changed_same_inode_size_mtime"] = measure(args.candidate, fast)
    drift = controls["changed_same_inode_size_mtime"]
    assert drift["exit_code"] and not drift["fast"] and "archive changed" in drift["diagnostic"]
    mount_check = subprocess.run([args.mount, "--generation", fast / "current", root / "lower",
                                  root / "changed-mount.sock", "--no-open"],
                                 capture_output=True, text=True, timeout=10)
    assert mount_check.returncode and "wrong base digest" in mount_check.stderr, mount_check.stderr
    assert not os.path.ismount(root / "lower")
    controls["mounted_generation_reverified_archive"] = "wrong base digest"
    with archive.open("r+b") as file:
        file.seek(index - 1)
        file.write(bytes([original]))
    os.utime(archive, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert digest(archive) == ARCHIVE
    controls["original_bytes_restored_drifted_identity"] = measure(args.candidate, fast)
    assert controls["original_bytes_restored_drifted_identity"]["outcome"] == "unchanged"
    assert not controls["original_bytes_restored_drifted_identity"]["fast"]
    idle_mounted(root, archive, args.mount, fast, upper, artifact, inherited, "still-inherited")
    controls["base_metadata_sidecar"] = metadata_sidecar_control(args)
    assert all(folder.joinpath("current").readlink() == Path("first") for folder in (base, fast))
    return dict(archive_bytes=archive.stat().st_size, expected_prior_sha256=inherited,
                previous_version="V5 peer", roots=len(trees), samples=samples, controls=controls,
                no_generation_created=True, exact_layers_retained=True, previous_edit_remounted=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "archive", "mount", "writer", "scratch", "output"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--working", type=Path)
    parser.add_argument("--pairs", type=int, default=4)
    args = parser.parse_args()
    if args.working:
        print(json.dumps(trial(args)))
        return
    assert not args.output.exists() and digest(args.archive) == ARCHIVE
    with tempfile.TemporaryDirectory(prefix="idle-advance-run-", dir=args.scratch) as temp:
        root = Path(temp)
        shutil.copyfile(args.archive, root / "base.anton")
        with (root / "base.anton").open("rb") as source:
            os.fsync(source.fileno())
        metadata = root / "metadata-control"
        metadata.mkdir()
        tools = root / "fixture-tools"
        tools.mkdir()
        (tools / "anton-archive").symlink_to(args.writer)
        (tools / "anton-checkpoint").symlink_to(args.baseline)
        fixture["fixture"](metadata, tools)
        report = json.loads(run("unshare", "-Urnm", "--propagation", "private", "--",
                               sys.executable, "-B", __file__, *sys.argv[1:], "--working", root))
    report.update(state="complete", kernel=os.uname().release, archive_sha256=ARCHIVE,
                  scratch_removed=not root.exists(), runner_sha256=digest(Path(__file__)),
                  binaries={key: digest(getattr(args, key)) for key in ("baseline", "candidate", "mount", "writer")})
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
