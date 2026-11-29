"""Compare an ordinary checkout with consuming a prepared APFS inode tree."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import platform
import resource
import shutil
import subprocess
import tempfile
import time

from device_io import apfs, delta, flush
from device_apfs import remount
from footprint_mac import image_capacity

LIB = ctypes.CDLL(None, use_errno=True)
MIB = 1024 * 1024
ARMS = ["git", "clone", "warm-seed", "standby", "warm-standby"]


def checked(result):
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def pages(files):
    resident = total = 0
    for file in files:
        with file.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_COPY) as memory:
            count = (len(memory) + mmap.PAGESIZE - 1) // mmap.PAGESIZE
            flags = (ctypes.c_ubyte * count)()
            start = ctypes.addressof(ctypes.c_char.from_buffer(memory))
            checked(LIB.mincore(ctypes.c_void_p(start), ctypes.c_size_t(len(memory)), flags))
            resident += sum(flag & 1 for flag in flags)
            total += count
    return [resident, total]


def read(files):
    count = 0
    buffer = bytearray(MIB)
    for file in files:
        with file.open("rb", buffering=0) as stream:
            while size := stream.readinto(buffer):
                count += size
    return count


def cpu():
    result = 0
    for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN):
        info = resource.getrusage(who)
        result += info.ru_utime + info.ru_stime
    return result


def measure(root, sample, function):
    before = sample()
    start_cpu, start = cpu(), time.monotonic_ns()
    result = function()
    duration, used = (time.monotonic_ns() - start) / 1e6, (cpu() - start_cpu) * 1000
    flush(root, False)
    return result, dict(ms=duration, cpu_ms=used, device=delta(before, sample()))


def trial(base, arm, binary, git, count, size, read_first):
    with apfs(base, owners=True) as (root, _, sample):
        env = dict(PATH=f"{git.parent}:/usr/bin:/bin:/usr/sbin:/sbin", HOME=str(root / "home"),
                   LANG="C", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   STRATA_HOME=str(root / "state"), STRATA_TRACE=str(base / "trace"))
        Path(env["HOME"]).mkdir()
        writer = arm in ("fresh-handoff", "evicted-handoff")
        late_seed = arm in ("fresh-clone", "fresh-handoff")
        if writer:
            env["ANTON_BENCH_RETAIN_WRITER"] = "1"
        if "standby" in arm or writer:
            env["ANTON_BENCH_STANDBY"] = "1"

        def run(*args):
            return subprocess.run(args, env=env, check=True, capture_output=True).stdout

        repo = root / "repo"
        run(git, "init", "-q", "-b", "main", repo)
        names = [f"asset-{n:04}.bin" for n in range(count)]
        expected = {}
        for name in names:
            payload = hashlib.shake_256(name.encode()).digest(size)
            (repo / name).write_bytes(payload)
            expected[name] = hashlib.sha256(payload).hexdigest()
        (repo / "exec").write_text("#!/bin/sh\nexit 0\n")
        (repo / "exec").chmod(0o755)
        (repo / "link").symlink_to(names[0])
        run(git, "-C", repo, "add", ".")
        run(git, "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=f@example.invalid",
            "commit", "-qm", "fixture")
        control = root / "io-control"
        control.write_bytes(os.urandom(MIB))
        flush(root, False)
        cap0 = image_capacity(root)
        def setup():
            if arm != "git":
                run(binary, "register", repo)
                assert any(json.loads(line).get("warm") for line in run(binary, "warm").splitlines())
        setup_cost = None
        if not late_seed:
            _, setup_cost = measure(root, sample, setup)
    with remount(base / "private.sparseimage", root) as sample:
        if late_seed:
            _, setup_cost = measure(root, sample, setup)
        seed = None if arm == "git" else next((root / "state").rglob("index.sha256")).parent / "tree"
        dest = root / "work"
        def provision():
            if writer:
                return (seed.with_name("benchmark-slot") / "tree" / names[0]).stat().st_ino
            if "standby" in arm:
                slot = seed.with_name("benchmark-slot")
                slot.mkdir(mode=0o700)
                checked(LIB.clonefile(os.fsencode(seed), os.fsencode(slot / "tree"), 3))
                if arm == "warm-standby":
                    assert read([slot / "tree" / name for name in names]) == size * count
                return (slot / "tree" / names[0]).stat().st_ino
            if arm == "warm-seed":
                assert read([seed / name for name in names]) == size * count
            return None
        standby_inode, prep = measure(root, sample, provision)
        staged_capacity = image_capacity(root)
        cmd = [git] if arm == "git" else [binary, "dispatch", git]
        _, creation = measure(root, sample, lambda: run(*cmd, "-C", repo, "worktree", "add", "--detach", dest, "HEAD"))
        data = [dest / name for name in names]
        same_inode = data[0].stat().st_ino == standby_inode
        assert same_inode == ("standby" in arm or writer)
        residency = pages(data)
        def status():
            assert run(git, "-C", dest, "status", "--porcelain") == b""
        def full():
            assert read(data) == size * count
        actions = [("read", full), ("status", status)] if read_first else [("status", status), ("read", full)]
        phases = {key: measure(root, sample, fn)[1] for key, fn in actions}
        cap1 = image_capacity(root)
        # Restore a consumed slot so the starting depth and ending depth agree. First slot
        # provisioning and this deliberately unused replacement are charged separately.
        _, refill = measure(root, sample, provision) if "standby" in arm else (None, None)
        cap2 = image_capacity(root)
        repeat = None
        if writer or arm in ("fresh-clone", "evicted-clone"):
            peer = root / "repeat"
            _, create_again = measure(root, sample, lambda: run(*cmd, "-C", repo, "worktree", "add", "--detach", peer, "HEAD"))
            peerfiles = [peer / name for name in names]
            resident_again = pages(peerfiles)
            n, read_again = measure(root, sample, lambda: read(peerfiles))
            assert n == size * count and peerfiles[0].stat().st_ino != data[0].stat().st_ino
            out, status_again = measure(root, sample, lambda: run(git, "-C", peer, "status", "--porcelain"))
            assert not out and [hashlib.sha256(p.read_bytes()).hexdigest() for p in peerfiles] == list(expected.values())
            repeat = dict(create=create_again, read=read_again, status=status_again, resident_before_read=resident_again)
        trace = base / "trace"
        assert (trace.read_text().splitlines() if trace.exists() else []) == ([] if arm == "git" else ["seed-hit"] * (1 + int(repeat is not None)))
        assert run(git, "-C", dest, "rev-parse", "HEAD") == run(git, "-C", repo, "rev-parse", "HEAD")
        assert run(git, "-C", dest, "ls-files", "--stage") == run(git, "-C", repo, "ls-files", "--stage")
        assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in data] == list(expected.values())
        assert (dest / "exec").stat().st_mode & 0o111 and (dest / "link").readlink() == Path(names[0])
        old = data[0].read_bytes()
        data[0].write_bytes(bytes([old[0] ^ 1]) + old[1:])
        assert run(git, "-C", dest, "status", "--porcelain") == f" M {names[0]}\n".encode()
        assert (repo / names[0]).read_bytes() == old
        if seed:
            assert (seed / names[0]).read_bytes() == old
        start = sample()
        with control.open("rb") as handle:
            fcntl.fcntl(handle, 48, 1)
            assert len(handle.read()) == MIB
        positive = delta(start, sample())
        assert positive["read_bytes"] >= MIB
        return dict(arm=arm, read_first=read_first, files=count, bytes_each=size, seed=setup_cost,
                    provision=prep, create=creation, resident_before_first_use=residency,
                    claimed_same_inode=same_inode, repeat=repeat, phases=phases, unused_refill=refill,
                    allocation_added=cap1-cap0, before_request_allocation=staged_capacity-cap0, allocation_with_refill=cap2-cap0,
                    read_control=positive, verified=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--git", type=Path, default=Path("/usr/bin/git"))
    parser.add_argument("--blocks", type=int, default=4)
    parser.add_argument("--files", type=int, default=32)
    parser.add_argument("--size", type=int, default=MIB)
    parser.add_argument("--arms", nargs="+", choices=ARMS + ["fresh-clone", "fresh-handoff", "evicted-handoff", "evicted-clone"], default=ARMS)
    args = parser.parse_args()
    records = []
    for block in range(args.blocks):
        arms = args.arms if block % 2 == 0 else list(reversed(args.arms))
        for arm in arms:
            scratch = Path(tempfile.mkdtemp(dir=args.out.parent)).resolve()
            try:
                rec = trial(scratch, arm, args.binary.resolve(), args.git, args.files, args.size,
                            block % 4 in (0, 3))
            finally:
                if not os.path.ismount(scratch / "apfs"):
                    shutil.rmtree(scratch)
            rec["block"] = block
            records.append(rec)
            result = dict(host=platform.platform(), git=subprocess.check_output([args.git, "--version"], text=True).strip(),
                          binary_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(),
                          samples=records, expected=args.blocks*len(args.arms))
            tmp = args.out.with_suffix(".tmp")
            tmp.write_text(json.dumps(result, indent=2) + "\n")
            tmp.replace(args.out)
            print(block, arm, rec["resident_before_first_use"], flush=True)


if __name__ == "__main__":
    main()
