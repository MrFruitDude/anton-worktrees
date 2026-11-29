"""Exercise the delta filesystem through ordinary Linux syscalls in a private namespace."""
import argparse
from contextlib import contextmanager
import errno
import hashlib
import json
import mmap
import os
from pathlib import Path
import random
import shutil
import socket
import struct
import subprocess
import tempfile
import time


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def run(*args, **kwargs):
    return subprocess.check_output(args, timeout=60, **kwargs)


def statistics(path):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(5)
        conn.connect(os.fspath(path))
        return json.loads(conn.makefile("rb").readline())


def counter_delta(start, end):
    return {f: end[f]-start[f] for f in start}


def advise_cold(path):
    with path.open("rb") as file:
        os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def quantiles(samples):
    ordered = sorted(samples)
    return {"p50_us": ordered[len(ordered)//2]/1000,
            "p95_us": ordered[(len(ordered)*95)//100]/1000}


def timed_reads(root, samples):
    durations = []
    for relative, offset, expected in samples:
        start = time.perf_counter_ns()
        fd = os.open(root/relative, os.O_RDONLY)
        try:
            obtained = os.pread(fd, len(expected), offset)
        finally:
            os.close(fd)
        durations.append(time.perf_counter_ns()-start)
        assert obtained == expected, (relative, offset)
    return quantiles(durations)


def mounted(path):
    # The controlled scratch names contain no characters escaped by mountinfo.
    assert not any(ch in str(path) for ch in (" ", chr(9), chr(10), chr(92)))
    return any(line.split()[4] == str(path) for line in
               Path("/proc/self/mountinfo").read_text().splitlines())


@contextmanager
def archive_mount(binary, archive, target, metrics, log, flags=(), allow_exit=False):
    target.mkdir()
    with log.open("wb") as errors:
        child = subprocess.Popen([binary, archive, target, metrics, *flags], stdout=errors, stderr=errors)
        try:
            timeout = time.monotonic()+10
            while not mounted(target):
                if child.poll() is not None:
                    raise RuntimeError(log.read_text())
                if time.monotonic()>timeout:
                    raise TimeoutError("waiting for archive mount")
                time.sleep(.02)
            assert mounted(target)
            yield child
        finally:
            if mounted(target):
                subprocess.run(["umount",target],check=True,timeout=15)
            if child.poll() is None:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    child.wait(timeout=5)
            assert not mounted(target)
            assert allow_exit or child.returncode == 0, log.read_text()


def rejects_escape(binary, archive, arena):
    malformed = arena/"malformed.anton"
    with archive.open("rb") as file:
        file.seek(-24, os.SEEK_END)
        trailer = file.read(24)
        offset, _reserved, _magic = struct.unpack("<QQ8s",trailer)
        file.seek(0)
        prefix = file.read(offset)
        contents = json.loads(file.read()[:-24])
    contents["items"][0]["path"] = "tree-00/../../escape"
    with malformed.open("wb") as file:
        file.write(prefix)
        file.write(json.dumps(contents).encode())
        file.write(trailer)
    mount = arena/"invalid"
    mount.mkdir()
    attempt = subprocess.run([binary,malformed,mount,arena/"invalid.sock"],
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
    assert attempt.returncode != 0 and b"unsafe archive path" in attempt.stderr
    assert not mounted(mount)


def assert_error(code, function):
    try:
        function()
    except OSError as error:
        assert error.errno == code, error
    else:
        raise AssertionError(f"missing expected errno {code}")


def overlay_probe(arena, lower, relative, expected):
    overlays = []
    result = {"status":"NOT_RUN"}
    try:
        for n in range(2):
            merged, upper, work = (arena/f"{name}{n}" for name in ("merged","upper","work"))
            for folder in (merged, upper, work):
                folder.mkdir()
            mount = subprocess.run(["mount","-t","overlay","overlay","-o",
                           f"lowerdir={lower},upperdir={upper},workdir={work},userxattr,index=off",
                           merged],capture_output=True,text=True,timeout=10)
            if mount.returncode:
                return {"status":"UNAVAILABLE","reason":mount.stderr.strip()}
            overlays.append((merged, upper))
        assert all(sha(merged/relative)==expected for merged, _ in overlays)
        one, first_upper = overlays[0]
        two, second_upper = overlays[1]
        with (one/relative).open("r+b") as editable:
            old = editable.read(1)
            editable.seek(0)
            editable.write(bytes([old[0]^1]))
        assert (first_upper/relative).is_file() and not (second_upper/relative).exists()
        assert sha(one/relative)!=expected and sha(two/relative)==sha(lower/relative)==expected
        env = {**os.environ,"GIT_CONFIG_GLOBAL":"/dev/null","GIT_CONFIG_NOSYSTEM":"1"}
        run("git","-C",one,"init","-qb","local",env=env)
        run("git","-C",one,"add",relative,env=env)
        status = run("git","-C",one,"status","--porcelain","--untracked-files=no",env=env).decode()
        assert status.splitlines() == [f"A  {relative.as_posix()}"], status
        assert not (two/".git").exists() and not (lower/".git").exists()
        result = {"status":"PASS","private_uppers":2,"native_copyup":True,
                  "git_detected_staged_change":True,"lower_hash_unchanged":True}
        return result
    finally:
        for merged, _ in reversed(overlays):
            subprocess.run(["umount",merged],check=True,timeout=15)
            assert not mounted(merged)


def consumer_probe(arena, native, mounted, expected):
    relative = next(path for path in expected if path.name.startswith("libzerocopy-")
                    and path.suffix==".rlib" and "debug" in path.parts)
    source = arena/"consumer.rs"
    source.write_text(
        'use zerocopy::IntoBytes; fn main() { assert_eq!([98u8,99].as_bytes(), &[98,99]); '
        'println!("archive consumer ok"); }\n')
    compiler = os.environ.get("RUSTC") or shutil.which("rustc")
    assert compiler, "rustc executable is required for the consumer probe"
    durations={}
    for mode,root in (("native",native),("mounted",mounted)):
        product=arena/f"consumer-{mode}"
        start=time.monotonic()
        run(compiler,"--edition=2021",source,"--extern",f"zerocopy={root/relative}",
            "-o",product)
        durations[mode]=time.monotonic()-start
        assert run(product).strip()==b"archive consumer ok"
    return {"compiler":run(compiler,"-V").decode().strip(),"library":str(relative),
            "native_and_mounted_executables_passed":True,"compile_wall_s":durations}


def service_down_probe(arena,binary,archive,relative,flags):
    mount=arena/"disconnected"
    with archive_mount(binary,archive,mount,arena/"disconnected.sock",
                       arena/"disconnected.log",flags,allow_exit=True) as child:
        file = mount/relative
        fd=os.open(file,os.O_RDONLY)
        try:
            tail = os.fstat(fd).st_size - 4096
            assert tail > 256 << 10
            cached = os.pread(fd,4096,0)
            assert len(cached)==4096
            child.kill()
            child.wait(timeout=5)

            def outcome(action):
                try:
                    return action()
                except OSError as e:
                    assert e.errno in (errno.ENOTCONN,errno.EIO),e
                    return errno.errorcode[e.errno]

            def verify_reopen():
                reopened = os.open(file,os.O_RDONLY)
                try:
                    data = os.pread(reopened,4096,0)
                    assert data == cached
                    return "cache hit"
                finally:
                    outcome(lambda: os.close(reopened))

            uncached = outcome(lambda: os.pread(fd,4096,tail))
            assert uncached in ("EIO", "ENOTCONN"),uncached
            cached_result = outcome(lambda: os.pread(fd,4096,0))
            if isinstance(cached_result,bytes):
                assert cached_result==cached
                cached_result="cache hit"
            reopened=outcome(verify_reopen)
        finally:
            close_error=outcome(lambda: os.close(fd))
        assert child.returncode == -9
    assert not mounted(mount)
    return {"uncached_preopened_read_errno":uncached,
            "cached_preopened_read":cached_result,"cached_reopen_read":reopened,
            "close_errno":close_error,"unmounted_after_disconnect":True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("binary","fixture","output","log"):
        parser.add_argument("--"+arg,type=Path,required=True)
    parser.add_argument("--no-open",action="store_true")
    a=parser.parse_args()
    flags = ("--no-open",) if a.no_open else ()
    assert os.getuid() == 0
    assert Path("/proc/self/uid_map").read_text().split()[1] != "0"
    subprocess.run(["mount","--make-rprivate","/"],check=True)
    native=a.fixture/"native"
    archive=a.fixture/"fixture.anton"
    groups=json.loads((a.fixture/"manifest.json").read_text())["groups"]
    expected={Path(f"tree-{ordinal:02}")/relative: row
              for ordinal,group in enumerate(groups) for relative,row in group["files"].items()}
    rng=random.Random(493)
    samples=[]
    for relative,row in sorted(expected.items()):
        fd=os.open(native/relative,os.O_RDONLY)
        try:
            for _ in range(8):
                offset=rng.randrange(0,row["bytes"]-4096)
                samples.append((relative,offset,os.pread(fd,4096,offset)))
        finally:
            os.close(fd)
    rng.shuffle(samples)
    observations={}
    for relative in expected:
        advise_cold(native/relative)
    observations["native_advised_cold"]=timed_reads(native,samples)
    observations["native_reopened_warm"]=timed_reads(native,samples)
    with tempfile.TemporaryDirectory(dir=a.fixture,prefix="isolated-") as tmp:
        work=Path(tmp)
        rejects_escape(a.binary,archive,work)
        advise_cold(archive)
        mount=work/"lower"
        metrics=work/"telemetry.sock"
        with archive_mount(a.binary,archive,mount,metrics,a.log,flags):
            assert {p.relative_to(mount) for p in mount.rglob("*") if p.is_file()}==set(expected)
            assert_error(errno.ENOENT,lambda:os.stat(mount/"absent"))
            relative=next(iter(sorted(expected)))
            assert_error(errno.ENOTDIR,lambda:os.stat(mount/relative/"child"))
            for access in (os.O_WRONLY,os.O_RDWR,os.O_RDONLY|os.O_TRUNC):
                assert_error(errno.EROFS,lambda:os.open(mount/relative,access))
            assert_error(errno.EROFS,lambda:os.open(mount/"new",os.O_WRONLY|os.O_CREAT,0o644))
            baseline=statistics(metrics)
            assert baseline["reads"]==0
            observations["mounted_first"]=timed_reads(mount,samples)
            time.sleep(.08)
            first=statistics(metrics)
            observations["mounted_reopened_warm"]=timed_reads(mount,samples)
            warm=statistics(metrics)
            first_delta=counter_delta(baseline,first)
            warm_delta=counter_delta(first,warm)
            assert first_delta["reads"]>0 and warm_delta["reads"]==0, (first_delta,warm_delta)
            assert warm_delta["opens"]==(0 if a.no_open else len(samples))
            assert first_delta["opens"]==(1 if a.no_open else len(samples)),first_delta
            mappers=0
            for relative,row in sorted(expected.items()):
                path=mount/relative
                assert path.stat().st_size==row["bytes"]
                with path.open("rb") as reader,(native/relative).open("rb") as real:
                    at=row["bytes"]//2
                    assert reader.seek(at)==at
                    real.seek(at)
                    assert reader.read(701)==real.read(701)
                    reader.seek(0,os.SEEK_END)
                    assert reader.read(1)==b""
                    with mmap.mmap(reader.fileno(),0,access=mmap.ACCESS_READ) as pages:
                        assert hashlib.sha256(pages).hexdigest()==row["sha256"]
                    mappers+=1
                assert sha(path)==row["sha256"]
            rlib=next(path for path in sorted(expected) if path.suffix==".rlib")
            members=run("ar","t",mount/rlib)
            assert members==run("ar","t",native/rlib) and members
            same_member=members.splitlines()[0].decode()
            assert run("ar","p",mount/rlib,same_member)==run("ar","p",native/rlib,same_member)
            consumer=consumer_probe(work,native,mount,expected)
            overlay=overlay_probe(work,mount,rlib,expected[rlib]["sha256"])
            assert statistics(metrics)["decode_errors"]==0
        assert not mounted(mount)
        large_elf = max(expected,key=lambda file: expected[file]["bytes"])
        disconnect=service_down_probe(work,a.binary,archive,large_elf,flags)
    result=dict(status="COMPLETE",mode="no-open" if a.no_open else "explicit-open",fixture_paths=len(expected),checksums=mappers,
                sample_paths=len(expected),samples=len(samples),read_bytes=4096,
                latency=observations,mounted_first_fuse=first_delta,mounted_warm_fuse=warm_delta,
                archive_sha256=sha(archive),binary_sha256=sha(a.binary),
                native_ar={"rlib_member_count":len(members.splitlines()),"member_extract":True},
                seek_and_eof=True,malformed_parent_path_rejected=True,read_only_errno="EROFS",
                clean_unmount=True,overlay=overlay,rust_consumer=consumer,
                service_lifetime=disconnect,kernel=os.uname().release)
    a.output.write_text(json.dumps(result,indent=2)+"\n")
    print(result,flush=True)


if __name__=="__main__":
    main()
