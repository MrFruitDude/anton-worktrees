"""Native Linux parity and rejection tests for the optional metadata lower."""
import argparse
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import tempfile
import time

from capture import bind_archive, capture, emit, HEADER, RECORD


def sha(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def decide(command):
    return subprocess.check_output(command,text=True,timeout=30)


def settime(file,nsec):
    os.utime(file,ns=(nsec,nsec))


def case(parent, packed, inventory):
    source = json.loads(inventory.read_text())
    groups = []
    group_roots = []
    paths = []
    original_modes = [0o444,0o755,0o640,0o644]
    for ordinal in (0,1):
        root = parent / f"native-{ordinal}"
        group_roots.append(root)
        files = {}
        for ext in (".rlib",".rmeta"):
            row = source["groups"][ordinal]
            selected = sorted(
                (r["bytes"],p,r) for p,r in row["files"].items()
                if p.endswith(ext) and "/debug/" in p and 128 << 10 <= r["bytes"] <= 512 << 10
            )[0]
            _, relative, spec = selected
            path = root/relative
            path.parent.mkdir(parents=True,exist_ok=True)
            input = Path(row["root"])/relative
            with os.fdopen(os.open(input,os.O_NOATIME|os.O_NOFOLLOW|os.O_RDONLY),"rb") as f:
                path.write_bytes(f.read())
            assert sha(path)==spec["sha256"]
            path.chmod(original_modes[len(paths)])
            settime(path,1_734_560_000_123_456_781+len(paths))
            paths.append(path)
            files[relative]=spec
        groups.append({"root":str(root),"files":files})
        for n,folder in enumerate((root,root/"target",root/"target/debug",root/"target/debug/deps")):
            folder.chmod(0o750 if n%2 else 0o755)
            settime(folder,1_734_570_000_987_654_321+n+ordinal)
    fixture={"groups":groups}
    manifest=parent/"manifest.json"
    manifest.write_text(json.dumps(fixture))
    out=parent/"fixture.anton"
    report=json.loads(decide([packed,"pack",manifest,out,"gear","4096","12","0","true"]))
    assert report["files"]==4
    return fixture, out, paths


def require_declined(fixture, reason):
    _, _, report = capture(fixture)
    assert report["rejected_file_paths"].get(reason,0) > 0, report


def exercise_capture(fixture, paths):
    sample = paths[2]
    pattern = sample.parent/"alias"
    os.link(sample,pattern)
    try:
        require_declined(fixture,"hard_link")
    finally:
        pattern.unlink()

    current = sample.parent/"original"
    sample.rename(current)
    sample.symlink_to(current.name)
    try:
        require_declined(fixture,"symlink")
    finally:
        sample.unlink()
        current.rename(sample)

    os.setxattr(sample,"user.metadata-test",b"owned test value")
    try:
        require_declined(fixture,"acl_or_xattr")
    finally:
        os.removexattr(sample,"user.metadata-test")

    decide(["setfacl","-m",f"u:{os.geteuid()+1}:r",sample])
    try:
        assert "system.posix_acl_access" in os.listxattr(sample)
        require_declined(fixture,"acl_or_xattr")
    finally:
        decide(["setfacl","-b",sample])
        sample.chmod(0o640)

    previous = sample.stat().st_gid
    others = [g for g in os.getgroups() if g != previous]
    actual_group_rejection = False
    if others:
        os.chown(sample,-1,others[0])
        try:
            require_declined(fixture,"other_owner_or_group")
            actual_group_rejection = True
        finally:
            os.chown(sample,-1,previous)

    previous_mode = stat.S_IMODE(sample.stat().st_mode)
    sample.chmod(previous_mode | stat.S_ISUID)
    try:
        require_declined(fixture,"special_mode")
    finally:
        sample.chmod(previous_mode)
    return actual_group_rejection


def host():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("binary","packer","inventory","output"):
        parser.add_argument("--"+key,type=Path,required=True)
    a=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="anton-meta-") as temp:
        parent=Path(temp)
        fixture,archive,paths=case(parent,a.packer.resolve(strict=True),a.inventory)
        group_check=exercise_capture(fixture,paths)
        dirs, files, coverage = capture(fixture,verify_content=True)
        assert not coverage["rejected_file_paths"]
        sidecar=parent/"metadata"
        before=sha(archive)
        emit(sidecar,bind_archive(archive,fixture),dirs,files)
        assert sidecar.stat().st_size==HEADER.size+RECORD.size*(len(dirs)+len(files))+32
        params=parent/"checks.json"
        params.write_text(json.dumps({"fixture":fixture,"dirs":dirs,"files":files}))
        found=decide(["unshare","-Urnm","--","python3","-B",Path(__file__).resolve(),"--inside",
                      a.binary.resolve(strict=True),parent])
        result=json.loads(found)
        assert sha(archive)==before
        result.update(archive_unchanged=True, sidecar_bytes=sidecar.stat().st_size,
                      rejects={"symlink":True,"hard_link":True,"xattr":True,"acl":True,
                               "special_mode":True,"other_group":group_check}, coverage=coverage)
        a.output.write_text(json.dumps(result,indent=2)+"\n")


def mounted(path):
    return any(line.split()[4]==str(path) for line in Path("/proc/self/mountinfo").read_text().splitlines())


@contextmanager
def fuse(binary,work):
    target=work/"lower"
    target.mkdir()
    c=subprocess.Popen([binary,work/"fixture.anton",target,work/"metrics",
                        work/"metadata","--no-open"],stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            if mounted(target):
                break
            if c.poll() is not None:
                raise RuntimeError(c.stderr.read().decode())
            time.sleep(.02)
        else:
            raise RuntimeError("did not mount")
        yield target
    finally:
        if mounted(target):
            decide(["umount",target])
        if c.poll() is None:
            try:
                c.wait(timeout=5)
            except subprocess.TimeoutExpired:
                c.kill()
                c.wait(timeout=5)
        assert c.returncode==0
        c.stderr.close()
        assert not mounted(target)


@contextmanager
def overlay(lower,work,num):
    upper,target,temporary=(work/f"{word}{num}" for word in ("upper","merged","work"))
    for folder in (upper,target,temporary):
        folder.mkdir()
    decide(["mount","-t","overlay","overlay","-o",
            f"lowerdir={lower},upperdir={upper},workdir={temporary},userxattr,index=off,metacopy=off",
            target])
    try:
        yield target, upper
    finally:
        decide(["umount",target])
        assert not mounted(target)


def read_meta(path):
    s=path.stat()
    return stat.S_IMODE(s.st_mode),s.st_mtime_ns


def bad_sidecars(binary,work):
    payload=(work/"metadata").read_bytes()
    cases={}
    tampered=bytearray(payload)
    tampered[0]^=1
    cases["sidecar_checksum"]=bytes(tampered)
    for key,offset in (("owner",16),("archive_binding",24),("mode_bits",HEADER.size),
                       ("node_count",8)):
        raw=bytearray(payload[:-32])
        raw[offset]^=0x80 if key!="mode_bits" else 0
        if key=="mode_bits":
            raw[offset+1]|=0x40
        cases[key]=bytes(raw)+hashlib.sha256(raw).digest()
    messages={"sidecar_checksum":b"checksum mismatch","owner":b"unsupported captured owner",
              "archive_binding":b"archive hash mismatch","mode_bits":b"invalid metadata row",
              "node_count":b"invalid sidecar counts"}
    target=work/"invalid"
    target.mkdir()
    for key,value in cases.items():
        path=work/f"bad-{key}"
        path.write_bytes(value)
        out=subprocess.run([binary,work/"fixture.anton",target,work/"invalid.sock",path],
                           check=False,capture_output=True,timeout=5)
        assert out.returncode!=0 and messages[key] in out.stderr,out.stderr
        assert not mounted(target)
    return sorted(cases)


def inside(binary,work):
    decide(["mount","--make-rprivate","/"])
    guards=bad_sidecars(binary,work)
    expected=json.loads((work/"checks.json").read_text())
    with fuse(binary,work) as lower:
        raw=next(line for line in Path("/proc/self/mountinfo").read_text().splitlines() if line.split()[4]==str(lower))
        assert {"ro","noexec","noatime","nosuid"}.issubset(set(raw.split()[5].split(","))),raw
        dirs=expected["dirs"]
        files=expected["files"]
        digests={f"tree-{i:02}/{rel}":row["sha256"]
                 for i,group in enumerate(expected["fixture"]["groups"])
                 for rel,row in group["files"].items()}
        assert all(tuple(record)==read_meta(lower/rel) for rel,record in {**dirs,**files}.items())
        assert all((lower/rel).stat().st_uid==0 and (lower/rel).stat().st_gid==0 for rel in files)
        assert all(sha(lower/rel)==digest for rel,digest in digests.items())
        assert all((lower/rel).stat().st_atime_ns==0 and (lower/rel).stat().st_ctime_ns==0 for rel in files)
        readonly=next(rel for rel,a in files.items() if a[0]==0o444)
        executable=next(rel for rel,a in files.items() if a[0]==0o755)
        original=sha(lower/readonly)
        for action,wanted in ((lambda: os.chmod(lower/readonly,0o600),errno.EROFS),
                              (lambda: os.open(lower/readonly,os.O_WRONLY),errno.EROFS),
                              (lambda: subprocess.run([lower/executable],timeout=5),errno.EACCES)):
            try:
                action()
            except OSError as e:
                assert e.errno==wanted,e
            else:
                raise AssertionError("lower unexpectedly modifiable or executable")
        with overlay(lower,work,0) as (first,u1), overlay(lower,work,1) as (second,u2):
            for fileset in (dirs,files):
                assert all(read_meta(first/rel)==read_meta(second/rel)==tuple(record)
                           for rel,record in fileset.items())
            decide(["setpriv","--bounding-set=-all","--inh-caps=-all","--ambient-caps=-all",
                    "--no-new-privs","python3","-B",Path(__file__).resolve(),"--owner-chmod",
                    first/readonly])
            assert (u1/readonly).is_file() and not (u2/readonly).exists()
            assert read_meta(first/readonly)==(0o600,files[readonly][1])
            edit_mtime=1_735_460_000_555_444_333
            with (first/readonly).open("r+b") as f:
                old=f.read(1); f.seek(0); f.write(bytes([old[0]^1]))
            settime(first/readonly,edit_mtime)
            assert read_meta(first/readonly)==(0o600,edit_mtime)
            assert sha(first/readonly)!=original and sha(second/readonly)==sha(lower/readonly)==original
            assert read_meta(second/readonly)==read_meta(lower/readonly)==tuple(files[readonly])

            second_file=executable
            second_original=sha(lower/second_file)
            (second/second_file).chmod(0o700)
            with (second/second_file).open("r+b") as f:
                old=f.read(1); f.seek(0); f.write(bytes([old[0]^1]))
            settime(second/second_file,edit_mtime+1)
            assert (u2/second_file).exists() and not (u1/second_file).exists()
            assert read_meta(second/second_file)==(0o700,edit_mtime+1)
            assert sha(first/second_file)==sha(lower/second_file)==second_original
            assert read_meta(first/second_file)==tuple(files[second_file])

            directory=next(rel for rel in dirs if rel.startswith("tree-01") and rel.endswith("/deps"))
            (first/directory).chmod(0o700)
            settime(first/directory,edit_mtime+2)
            assert read_meta(first/directory)==(0o700,edit_mtime+2)
            assert read_meta(second/directory)==read_meta(lower/directory)==tuple(dirs[directory])
        assert all(tuple(record)==read_meta(lower/rel) for rel,record in {**dirs,**files}.items())
        assert all(sha(lower/rel)==digest for rel,digest in digests.items())
    print(json.dumps(dict(status="COMPLETE",file_parity=len(files),directory_parity=len(dirs),
                          exact_nanosecond_mtime=True, read_only_mode=True, executable_mode_noexec=True,
                          independent_copy_up=2, directory_edit_isolated=True,
                          owner_chmod_without_capabilities=True, ownership_identity_checked=True,
                          all_content_hashes_preserved=True, synthetic_lower_atime_and_ctime=True,
                          malformed_sidecars_rejected=guards, clean_unmount=True,
                          kernel=os.uname().release)),flush=True)


if __name__=="__main__":
    import sys
    if len(sys.argv)>1 and sys.argv[1]=="--inside":
        inside(Path(sys.argv[2]),Path(sys.argv[3]))
    elif len(sys.argv)>1 and sys.argv[1]=="--owner-chmod":
        file=Path(sys.argv[2])
        assert file.stat().st_uid==os.geteuid()
        effective=next(row.split()[1] for row in Path("/proc/self/status").read_text().splitlines()
                       if row.startswith("CapEff:"))
        assert int(effective,16)==0
        file.chmod(0o600)
    else:
        host()
