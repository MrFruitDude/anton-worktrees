"""Measure and validate generation mounts using a sealed disposable Btrfs archive."""
import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import time

HERE=Path(__file__).resolve().parent
CHUNKS=HERE.parents[1]
QUAL=runpy.run_path(str(CHUNKS/"managed-close/qualification/verify.py"))
APP=runpy.run_path(str(CHUNKS/"managed-close/t3-terminal/verify.py"))
RUN,DIGEST,RECORD=(QUAL[key] for key in ("run","digest","record"))
FUSE=APP["T3"]["MOUNT"]
BASE_SHA="07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853"
ORDER=(("stock","verity"),("verity","stock"))*2
MEASURE=0xc0046686
ENABLE=0x40806685
READ_METADATA=0xc0286687


def ms(start):
    return (time.monotonic_ns()-start)/1e6


def copy_base(source,target):
    # The source is the pre-existing private archive. Only newly copied inodes
    # under the Btrfs scratch directory are ever sealed.
    assert not target.exists()
    started=time.monotonic_ns()
    with os.fdopen(os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NOATIME),"rb") as src,target.open("xb") as dst:
        shutil.copyfileobj(src,dst,1<<20)
        dst.flush()
        os.fsync(dst.fileno())
    assert target.stat().st_nlink==1 and (source.stat().st_dev,source.stat().st_ino)!=(
        target.stat().st_dev,target.stat().st_ino)
    return ms(started)


def measurement(file):
    out=bytearray(68)
    struct.pack_into("=HH",out,0,0,64)
    fcntl.ioctl(file.fileno(),MEASURE,out,True)
    assert struct.unpack_from("=HH",out)==(1,32)
    return bytes(out[4:36]).hex()


def seal(file):
    started=time.monotonic_ns()
    with file.open("rb") as handle:
        fcntl.ioctl(handle.fileno(),ENABLE,struct.pack("=IIII",1,1,4096,0)+bytes(112))
        digest=measurement(handle)
    return ms(started),digest


def verity_metadata(path,kind):
    try:
        buffer=ctypes.create_string_buffer(65536)
        offset=0
        with path.open("rb") as file:
            while True:
                arg=bytearray(struct.pack("=QQQQQ",kind,offset,len(buffer),ctypes.addressof(buffer),0))
                received=fcntl.ioctl(file.fileno(),READ_METADATA,arg,True)
                if received==0:
                    return dict(bytes=offset)
                offset+=received
                assert offset<16<<20
    except OSError as failure:
        return dict(errno=failure.errno)


def proc(pid):
    root=Path(f"/proc/{pid}")
    io=dict(line.split(":") for line in (root/"io").read_text().splitlines())
    cpu=int((root/"schedstat").read_text().split()[0])
    return dict(characters_read=int(io["rchar"]),storage_read_bytes=int(io["read_bytes"]),
                main_thread_cpu_ns=cpu)


@contextmanager
def opened(binary,root,label,*arguments,fast=False):
    lower,sock=root/"lower",root/f"{label}.sock"
    lower.mkdir(exist_ok=True)
    started=time.monotonic_ns()
    command=[binary,*arguments,lower,sock,"--no-open"]
    if fast:
        command.append("--verity-fast")
    logfile=root/f"{label}.log"
    with logfile.open("wb") as sink:
        child=subprocess.Popen(command,stdout=sink,stderr=sink)
        try:
            deadline=time.monotonic()+10
            while not os.path.ismount(lower):
                if child.poll() is not None or time.monotonic()>=deadline:
                    raise RuntimeError(logfile.read_text().replace(str(root),"<runtime>"))
                time.sleep(.002)
            yield lower,sock,child.pid,ms(started),logfile
        finally:
            if os.path.ismount(lower):
                RUN("umount",lower)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
            sock.unlink(missing_ok=True)
    assert child.returncode==0 and not os.path.ismount(lower)


def condition(path,temperature):
    started=time.monotonic_ns()
    with path.open("rb") as file:
        if temperature=="cold":
            os.posix_fadvise(file.fileno(),0,0,os.POSIX_FADV_DONTNEED)
        else:
            while file.read(1<<20):
                pass
    return ms(started)


def trial(args,root,archive,generation,sample,prefix,mode,temp,number):
    fast=mode=="verity"
    warmed=condition(archive,temp)
    binary=args.candidate_mount if fast else args.stock_mount
    with opened(binary,root,f"{temp}-{number}-{mode}","--generation",generation,fast=fast) as (
            lower,sock,pid,ready,log):
        startup=proc(pid)
        route=log.read_text()
        assert ("base verification: fs-verity" in route)==fast
        began=time.monotonic_ns()
        with (lower/sample).open("rb",buffering=0) as file:
            opened_at=time.monotonic_ns()
            data=file.read(4096)
            finished=time.monotonic_ns()
        assert hashlib.sha256(data).hexdigest()==prefix
        after=proc(pid)
        metrics=FUSE.telemetry(sock)
        assert metrics["decode_errors"]==0 and metrics["bytes"]>=4096
        return dict(mode=mode,temperature=temp,conditioning_ms=warmed,mount_ready_ms=ready,
                    startup=startup,first_open_us=(opened_at-began)/1e3,
                    first_read_4k_us=(finished-opened_at)/1e3,
                    first_open_read_4k_us=(finished-began)/1e3,
                    first_open_read_process={key:after[key]-startup[key] for key in startup},
                    first_fuse_payload=metrics["bytes"],first_fuse_reads=metrics["reads"],
                    used_verity_fast_path=fast)


def capture(tool,*argv):
    result=subprocess.check_output([tool,*argv],text=True,timeout=60)
    return json.loads(result)


def confirmed(args,root,generation,sample,wanted,route):
    with opened(args.candidate_mount,root,"confirmation","--generation",generation,fast=True) as (lower,_,_,_,log):
        assert f"base verification: {route}" in log.read_text()
        assert QUAL["record"](lower/sample)==wanted


def rejected(args,root,generation,label,reason,prefix=()):
    target,endpoint=root/"negative-target",root/f"{label}.sock"
    target.mkdir(exist_ok=True)
    child=subprocess.Popen([*prefix,args.candidate_mount,"--generation",generation,target,endpoint,"--verity-fast"],
                            stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    try:
        _,stderr=child.communicate(timeout=12)
        assert child.returncode and reason in stderr,stderr.replace(str(root),"<runtime>")
        assert not os.path.ismount(target) and not endpoint.exists()
        return dict(exit_code=child.returncode,expected_diagnostic=reason,mount_absent=True)
    finally:
        if os.path.ismount(target):
            RUN("umount",target)
        if child.poll() is None:
            child.kill()
            child.wait()


def rewrite_receipt(generation,receipt):
    encoded=json.dumps(receipt,indent=2).encode()
    (generation/"reopen.json").write_bytes(encoded)
    (generation/"reopen.sha256").write_bytes(hashlib.sha256(encoded).digest())


def controls(args,root,archive,generation,sample,expected):
    record={}
    receipt=json.loads((generation/"reopen.json").read_text())
    legacy=root/"legacy"
    legacy.mkdir()
    rewrite_receipt(legacy,{key:value for key,value in receipt.items() if key!="verity_proof"})
    confirmed(args,root,legacy,sample,expected,"full SHA-256")
    record["legacy_receipt_full_hash"]=True
    with (legacy/"reopen.json").open("ab") as file:
        file.write(b"\n")
    record["changed_receipt"]=rejected(
        args,root,legacy,"receipt","reopen receipt checksum mismatch")
    wrong_proof=root/"wrong-proof"
    wrong_proof.mkdir()
    erroneous=json.loads(json.dumps(receipt))
    erroneous["verity_proof"]["verity_sha256"][0]^=1
    rewrite_receipt(wrong_proof,erroneous)
    confirmed(args,root,wrong_proof,sample,expected,"full SHA-256")
    record["mismatched_measurement_full_hash"]=True
    with opened(args.candidate_mount,root,"default","--generation",generation) as (lower,_,pid,_,log):
        assert "base verification: fs-verity" not in log.read_text()
        assert proc(pid)["characters_read"]>=archive.stat().st_size
        assert RECORD(lower/sample)==expected
    record["default_preserved_full_byte_hash"]=True
    checkpoint=Path(receipt["checkpoint"])
    initial=checkpoint.read_bytes()
    try:
        changed=bytearray(initial)
        changed[48]^=1
        checkpoint.write_bytes(changed)
        record["changed_checkpoint_same_trailer"]=rejected(
            args,root,generation,"checkpoint","sidecar checksum")
    finally:
        checkpoint.write_bytes(initial)
    intact=archive.with_name("sealed-inode")
    archive.rename(intact)
    try:
        copy_base(intact,archive)
        confirmed(args,root,generation,sample,expected,"full SHA-256")
        record["identical_unsealed_substitute_full_hash"]=True
        seal(archive)
        confirmed(args,root,generation,sample,expected,"full SHA-256")
        record["identical_sealed_substitute_full_hash"]=True
        archive.unlink()
        copy_base(intact,archive)
        with archive.open("r+b") as file:
            file.seek(1<<20)
            original=file.read(1)
            file.seek(1<<20)
            file.write(bytes([original[0]^1]))
            file.flush()
            os.fsync(file.fileno())
        seal(archive)
        record["altered_sealed_substitute"]=rejected(args,root,generation,"altered","wrong base digest")
        archive.unlink()
        archive.symlink_to(intact)
        record["symlink_substitute"]=rejected(args,root,generation,"symlink","Too many levels of symbolic links")
    finally:
        archive.unlink(missing_ok=True)
        intact.rename(archive)
    confirmed(args,root,generation,sample,expected,"full SHA-256")
    record["original_restored_and_full_hash_reopened"]=True
    permissions=archive.stat().st_mode & 0o777
    try:
        archive.chmod(0)
        record["archive_without_read_permission"]=rejected(
            args,root,generation,"permission","Permission denied",
            prefix=("setpriv","--bounding-set=-dac_override,-dac_read_search","--"))
    finally:
        archive.chmod(permissions)
    return record


def exercise(args,root,archive,report,save):
    entries=json.loads(args.inventory.read_text())["groups"]
    first=entries[0]["files"]
    relative,=(name for name in first if name.startswith("target/release/deps/libzerocopy-") and name.endswith(".rlib"))
    scoped=Path("tree-00")/relative
    sibling=Path("tree-03")/relative
    selected=first[relative]["sha256"]
    assert entries[3]["files"][relative]["sha256"]==selected
    trees=[]
    for i in range(len(entries)):
        tree=root/f"tree-{i:02}"
        (tree/"target").mkdir(parents=True)
        trees.append(tree)
    layers,seed,empty=(root/name for name in ("native-layers","seed.side","empty.json"))
    layers.mkdir()
    empty.write_text("[]")
    capture(args.stock_packer,"pack-metadata",archive,layers,empty,seed)
    with opened(args.stock_mount,root,"prepare",archive,seed) as (lower,_,_,_,_):
        with QUAL["overlays"](trees,lower,layers):
            assert DIGEST(lower/scoped)==selected
            with (lower/scoped).open("rb") as file:
                prefix=hashlib.sha256(file.read(4096)).hexdigest()
            file=trees[0]/relative
            file.chmod(0o640)
            stamp=1_731_234_567_123_456_789
            os.utime(file,ns=(stamp,stamp))
            expected=RECORD(file)
            assert expected["sha256"]==selected
    generation=root/"generation"
    began=time.monotonic_ns()
    first=capture(args.candidate_packer,"close",archive,seed,layers,generation)
    report["full_close_proof_ms"]=ms(began)
    assert first["capture"]["files"]==1 and first["outcome"]=="checkpointed"
    proof=first["verity_proof"]
    assert bytes(proof["byte_sha256"]).hex()==BASE_SHA
    assert bytes(proof["verity_sha256"]).hex()==report["seal"]["verity_sha256"]
    identity=archive.stat()
    assert (proof["identity"]["dev"],proof["identity"]["ino"])==(identity.st_dev,identity.st_ino)
    report["captured_matching_bound_verity_proof"]=True
    report["pairs"]=[]
    for temp in ("cold","warm"):
        for i,order in enumerate(ORDER,1):
            pair=dict(temperature=temp,number=i,arms=[])
            for mode in order:
                result=trial(args,root,archive,generation,scoped,prefix,mode,temp,i)
                pair["arms"].append(result)
                print(temp,i,mode,round(result["mount_ready_ms"],2),result["startup"]["characters_read"],flush=True)
            report["pairs"].append(pair)
            save()

    successor=root/"next"
    with opened(args.candidate_mount,root,"edit-reopen","--generation",generation,fast=True) as (lower,_,_,_,log):
        assert "base verification: fs-verity" in log.read_text()
        with QUAL["overlays"](trees,lower,Path(first["layers"])):
            assert RECORD(trees[0]/relative)==expected and DIGEST(lower/sibling)==selected
            writer=trees[0]/relative
            with writer.open("r+b") as file:
                assert file.read(8)==b"!<arch>\n"
                file.seek(16)
                file.write(b"1700000010  ")
                file.flush()
                os.fsync(file.fileno())
            os.utime(writer,ns=(stamp+1,stamp+1))
            changed=RECORD(writer)
            assert changed["sha256"]!=selected and DIGEST(lower/scoped)==selected
            assert DIGEST(trees[3]/relative)==selected
    next_receipt=capture(args.candidate_packer,"close-next",generation,successor)
    assert next_receipt["capture"]["files"]==1 and next_receipt["verity_proof"]["verity_sha256"]==proof["verity_sha256"]
    confirmed(args,root,successor,scoped,changed,"fs-verity")
    with opened(args.stock_mount,root,"stock-reopen","--generation",successor) as (lower,_,_,_,_):
        assert RECORD(lower/scoped)==changed and DIGEST(lower/sibling)==selected
    report["reopen"]=dict(edit_hash=changed["sha256"],unchanged_sibling_hash=selected,
                          fast_and_stock_verified=True,full_close_next_recaptured_proof=True)
    report["controls"]=controls(args,root,archive,generation,scoped,expected)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("base","inventory","stock-packer","stock-mount","candidate-packer","candidate-mount",
                "btrfs-scratch","runtime-scratch","output"):
        parser.add_argument("--"+key,type=Path,required=True)
    parser.add_argument("--private-root",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--private-archive",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    for key,value in vars(args).items():
        if isinstance(value,Path):
            setattr(args,key,value.resolve(strict=key!="output"))
    if args.output.exists() and args.private_root is None:
        parser.error("choose a new output")
    mnt=os.readlink("/proc/self/ns/mnt")
    report=(json.loads(args.output.read_text()) if args.private_root else
            dict(state="running",architecture=os.uname().machine,kernel=os.uname().release,
                 base_bytes=args.base.stat().st_size,base_sha256=BASE_SHA,
                 tool_sha256={name:DIGEST(getattr(args,name)) for name in (
                     "stock_packer","stock_mount","candidate_packer","candidate_mount","inventory")},
                 runner_sha256=DIGEST(Path(__file__))))
    def save():
        temp=args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(report,indent=2)+"\n")
        temp.replace(args.output)
    if args.private_root:
        assert mnt!=os.environ["ANTON_VERITY_PARENT_MNT"]
        exercise(args,args.private_root,args.private_archive,report,save)
        save()
        return
    assert RUN("findmnt","-n","-T",args.btrfs_scratch,"-o","FSTYPE")=="btrfs"
    assert report["base_bytes"]==77833562
    save()
    try:
        with tempfile.TemporaryDirectory(prefix="verity-btrfs-",dir=args.btrfs_scratch) as private, \
             tempfile.TemporaryDirectory(prefix="vr-",dir=args.runtime_scratch) as runtime:
            archive=Path(private)/"base.anton"
            copy_ms=copy_base(args.base,archive)
            assert DIGEST(archive)==BASE_SHA
            before=archive.stat().st_blocks*512
            seal_ms,digest=seal(archive)
            after=archive.stat().st_blocks*512
            report["seal"]=dict(copy_ms=copy_ms,enable_ms=seal_ms,verity_sha256=digest,
                                before_inode_allocated_bytes=before,after_inode_allocated_bytes=after,
                                merkle_tree=verity_metadata(archive,1),descriptor=verity_metadata(archive,2))
            save()
            result=subprocess.run(["unshare","-Urnm","--propagation","private","--",
                sys.executable,"-B",*sys.argv,"--private-root",runtime,"--private-archive",archive],
                env=os.environ | {"ANTON_VERITY_PARENT_MNT":mnt},timeout=200)
            report=json.loads(args.output.read_text())
            result.check_returncode()
        report.update(state="complete",scratch_removed=not Path(private).exists() and not Path(runtime).exists())
        save()
    except BaseException as error:
        report.update(state="failed",error_type=type(error).__name__)
        save()
        raise


if __name__=="__main__":
    main()
