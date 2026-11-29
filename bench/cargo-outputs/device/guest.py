"""PID 1 for the dedicated Cargo-output Btrfs capacity and block-counter trial."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import stat
import subprocess
import time
import traceback

import device_io as dio
from inventory import key, mapping

LIB = ctypes.CDLL(None, use_errno=True)
ROOT = Path("/fixture")
DISK = "/dev/vdb"
MOUNT_FLAGS = 1024  # MS_NOATIME


def mount(device, target, filesystem, flags=0, options=None):
    if LIB.mount(os.fsencode(device), os.fsencode(target), filesystem.encode(), ctypes.c_ulong(flags), options):
        raise OSError(ctypes.get_errno(), f"mounting {device} on {target}")


def device_mount():
    mount(DISK, ROOT, "btrfs", MOUNT_FLAGS, b"compress=zstd:3")
    mount_line, = (line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                   if line.split()[4] == str(ROOT))
    assert "compress=zstd:3" in mount_line.split()[-1].split(",")


def remount():
    dio.flush(ROOT, True)
    if LIB.umount(os.fsencode(ROOT)):
        raise OSError(ctypes.get_errno(), "remount unmount")
    device_mount()


def capacity():
    filesystem, = Path("/sys/fs/btrfs").glob("*-*-*-*-*")
    return {part: int((filesystem / "allocation" / part / "disk_used").read_text())
            for part in ("data", "metadata", "system")}


def status():
    use = [resource.getrusage(target) for target in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
    cpu = sum(row.ru_utime + row.ru_stime for row in use)
    raw = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:]))
    busy = sum(raw[i] for i in (0, 1, 2, 5, 6)) / os.sysconf("SC_CLK_TCK")
    io = dio.linux_stats(Path("/sys/block/vdb/stat").read_text())
    return time.monotonic(), cpu, busy, io


def cost(start, end):
    return dict(wall_seconds=end[0]-start[0], process_cpu_seconds=end[1]-start[1],
                guest_busy_cpu_seconds=end[2]-start[2], vdb=dio.delta(start[3], end[3]))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def physical(path):
    meta = path.stat()
    evidence = mapping(dict(path=path, size=meta.st_size, token=key(meta)))
    assert evidence is not None, path.name
    return evidence


def run():
    assert os.getpid() == 1
    mount("proc", "/proc", "proc")
    mount("sysfs", "/sys", "sysfs")
    if not Path(DISK).exists():
        mount("devtmpfs", "/dev", "devtmpfs")
    args = dict(value.split("=", 1) for value in Path("/proc/cmdline").read_text().split() if "=" in value)
    assert args["root"] == "/dev/vda"
    enabled = args["arm"] == "cargo"
    assert enabled or args["arm"] == "stock"
    device_mount()
    remount()
    empty = capacity()
    start = status()
    binary = "/usr/bin/anton-worktrees"
    env = dict(HOME="/tmp", PATH="/usr/bin:/bin", LANG="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", STRATA_HOME=str(ROOT / "state"))

    def cmd(*argv, env=env, cwd=None):
        result = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=90)
        if result.returncode:
            raise RuntimeError((str(argv[0]), result.returncode, result.stderr[-2400:]))
        return result.stdout.strip()

    assert cmd(binary, "--version") == "strata-worktrees 0.3.0-alpha.2"
    trees = [ROOT / name for name in ("source", "checkout-a", "checkout-b", "checkout-c")]
    repo = trees[0]
    cmd("git", "init", "-q", "--initial-branch=main", repo)
    (repo / ".gitignore").write_text("/target/\n")
    (repo / "README.md").write_text("Disposable Cargo artifact capacity fixture.\n")
    cmd("git", "-C", repo, "add", ".")
    cmd("git", "-C", repo, "-c", "user.name=Fixture", "-c",
        "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")
    for tree in trees[1:]:
        cmd("git", "-C", repo, "worktree", "add", "-q", "--detach", tree)
    scope = json.loads(Path("/fixture-spec.json").read_text())
    files = scope["corpus"] + scope["reader"]
    divergent = files[0]["name"]
    rel = Path("target/debug/deps")
    divergent_checksum = None
    for i, tree in enumerate(trees):
        directory = tree / rel
        directory.mkdir(parents=True)
        for record in files:
            target = directory / record["name"]
            with (Path("/artifacts") / record["name"]).open("rb") as reader, target.open("xb") as output:
                shutil.copyfileobj(reader, output)
            target.chmod(record["mode"])
            if i == len(trees) - 1 and record["name"] == divergent:
                with target.open("r+b") as stream:
                    byte = stream.read(1)
                    stream.seek(0)
                    stream.write(bytes((byte[0] ^ 1,)))
                divergent_checksum = digest(target)
                assert divergent_checksum != record["sha256"]
    cmd(binary, "register", repo)
    dio.flush(ROOT, True)
    setup_done = status()
    before_witness = []
    encoded = 0
    for record in files:
        parts = [physical(tree / rel / record["name"]) for tree in trees]
        assert len({item[0] for item in parts}) == len(trees)
        encoded += sum(bool(item[1] & 8) for item in parts)
        before_witness.append(parts[-1][0] if record["name"] == divergent else None)
    assert encoded > 0
    before_drain = status()
    calls = []
    maintain_env = env | ({"STRATA_CARGO_OUTPUTS": "1"} if enabled else {})
    for _ in range(80):
        row = json.loads(cmd(binary, "maintain", env=maintain_env))
        assert ("cargo_outputs" in row) is enabled
        calls.append(row)
        if row["status"] == "idle":
            break
    else:
        raise RuntimeError("maintenance failed to drain")
    dio.flush(ROOT, True)
    drained = status()
    remount()
    final = capacity()
    settled = status()
    growth = {part: final[part] - empty[part] for part in final}
    accepted = sum(row["cargo_outputs"]["debug"]["bytes_accepted"] for row in calls) if enabled else 0
    expected = 3 * sum(row["size"] for row in files) - files[0]["size"]
    assert accepted == (expected if enabled else 0), (accepted, expected)
    manifest = hashlib.sha256()
    shared = encoded_final = archive_reads = 0
    for j, record in enumerate(files):
        marks = []
        for i, tree in enumerate(trees):
            artifact = tree / rel / record["name"]
            actual_hash = digest(artifact)
            expected_hash = divergent_checksum if i == len(trees)-1 and record["name"] == divergent else record["sha256"]
            assert actual_hash == expected_hash and artifact.stat().st_size == record["size"]
            assert stat.S_IMODE(artifact.stat().st_mode) == record["mode"] and artifact.stat().st_nlink == 1
            area, flags = physical(artifact)
            encoded_final += bool(flags & 8)
            marks.append(area)
            if artifact.suffix == ".rlib":
                assert cmd("ar", "t", artifact)
                archive_reads += 1
            manifest.update(f"{i}\t{record['name']}\t{record['mode']}\t{record['size']}\t{actual_hash}\n".encode())
        if record["name"] == divergent:
            assert marks[-1] == before_witness[j] and marks[-1] != marks[0]
            peers = marks[1:-1]
        else:
            peers = marks[1:]
        shared += sum(mark == marks[0] for mark in peers)
        if enabled:
            assert all(mark == marks[0] for mark in peers)
        else:
            assert len(set(marks)) == len(trees)
    for tree in trees:
        assert cmd("git", "-C", tree, "status", "--porcelain") == ""

    rustc = "/toolchain/bin/rustc"
    cargo = "/toolchain/bin/cargo"
    read_checks = {}
    for record in scope["reader"]:
        artifact = trees[1] / rel / record["name"]
        before_read = physical(artifact)
        read_env = env | dict(RUSTC=rustc, CARGO_TARGET_DIR="/tmp/cargo-" + artifact.suffix[1:],
                              CARGO_ENCODED_RUSTFLAGS=f"--extern\x1fdevice_fixture={artifact}")
        cmd(cargo, "check", "--offline", "--quiet", cwd="/consumer", env=read_env)
        assert digest(artifact) == record["sha256"] and physical(artifact) == before_read
        read_checks[artifact.suffix] = True
    assert capacity() == final
    if LIB.umount(os.fsencode(ROOT)):
        raise OSError(ctypes.get_errno(), "final unmount")
    return dict(
        arm=args["arm"], sample=int(args["sample"]), verified=True, kernel=os.uname().release,
        rustc=cmd(rustc, "--version"), compression="compress=zstd:3", worktrees=len(trees),
        inventory_files_per_tree=len(scope["corpus"]), reader_files_per_tree=len(scope["reader"]),
        divergent_artifact=divergent, divergent_sha256=divergent_checksum,
        all_artifacts_encoded_before=encoded, all_artifacts_encoded_after=encoded_final,
        same_map_extra_artifacts=shared, accepted_logical_bytes=accepted,
        post_remount_archive_reads=archive_reads, post_remount_cargo_checks=read_checks,
        manifest_sha256=manifest.hexdigest(), capacity_empty=empty, capacity_settled=final,
        capacity_delta=growth | {"total": sum(growth.values())},
        setup=cost(start, setup_done), before_drain_checks=cost(setup_done, before_drain),
        drain=cost(before_drain, drained), settle=cost(drained, settled),
        setup_through_settle=cost(start, settled), maintain_calls=calls,
    )


if __name__ == "__main__":
    try:
        print("RESULT " + json.dumps(run()), flush=True)
    except BaseException:
        traceback.print_exc()
    finally:
        LIB.reboot(0x4321fedc)
