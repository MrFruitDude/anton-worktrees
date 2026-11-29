"""Native EROFS, compressed Btrfs and isolated OverlayFS mounts in a throwaway guest."""
import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import random
import shutil
import subprocess
import time
import traceback

LIB = ctypes.CDLL(None, use_errno=True)
EROFS = Path("/sealed")
DATA = Path("/fixture")
RUSTC = Path("/toolchain/bin/rustc")
MS_RDONLY, MS_NOATIME = 1,1024


def require(ok, label):
    if not ok:
        raise RuntimeError(label)


def mount(source, target, fs, flags=0, options=None):
    if LIB.mount(os.fsencode(source),os.fsencode(target),fs.encode(),flags,
                 None if options is None else options.encode()):
        raise OSError(ctypes.get_errno(), f"mount {fs}")


def umount(path):
    if LIB.umount(os.fsencode(path)):
        raise OSError(ctypes.get_errno(),"unmount")


def module(path):
    with open(path,"rb") as file:
        if LIB.syscall(313,file.fileno(),b"",0)<0:
            raise OSError(ctypes.get_errno(),f"finit_module {Path(path).name}")


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        require(LIB.syncfs(fd)==0,"syncfs")
    finally:
        os.close(fd)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def run(*args, cwd=None, extra=None):
    env=dict(PATH="/toolchain/bin:/usr/bin:/bin",HOME="/tmp",LC_ALL="C",
             GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null")
    if extra:
        env.update(extra)
    return subprocess.run(args,cwd=cwd,env=env,text=True,capture_output=True,timeout=30)


def allocation():
    volume, = Path("/sys/fs/btrfs").glob("*-*-*-*-*")
    return {k:int((volume/"allocation"/k/"disk_used").read_text())
            for k in ("data","metadata","system")}


def meter(disk):
    fields=list(map(int,(Path("/sys/block")/disk/"stat").read_text().split()))
    return dict(read_ops=fields[0],read_bytes=fields[2]*512,write_ops=fields[4],write_bytes=fields[6]*512)


def delta(a,b):
    return {k:b[k]-a[k] for k in a}


def ranges(rows):
    r=random.Random(57932)
    for _ in range(1024):
        record=rows[r.randrange(len(rows))]
        size=min(record["bytes"],4096)
        offset=r.randint(0,record["bytes"]-size)
        yield record["path"],offset,size


def read(root,record):
    rel,offset,length=record
    fd=os.open(root/rel,os.O_RDONLY)
    try:
        data=os.pread(fd,length,offset)
    finally:
        os.close(fd)
    require(len(data)==length,"short range")
    return data


def percentiles(values):
    s=sorted(values)
    return dict(p50_us=s[511]/1000,p95_us=s[972]/1000,p99_us=s[1013]/1000)


def verify_mount(entries):
    regular={p.relative_to(EROFS).as_posix() for p in EROFS.rglob("*") if p.is_file()}
    require(regular=={item["path"] for item in entries},"filesystem inventory mismatch")
    start=time.monotonic()
    for item in entries:
        path=EROFS/item["path"]
        require(path.stat().st_size==item["bytes"] and sha(path)==item["sha256"],"image hash mismatch")
    return time.monotonic()-start


def baseline(entries):
    stock=DATA/"stock"
    stock.mkdir()
    for spec in entries:
        rel=spec["path"]
        target=stock/rel
        target.parent.mkdir(parents=True,exist_ok=True)
        with (EROFS/rel).open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src,dst,1<<20)
        require(target.stat().st_nlink==1,"native file alias")
    sync(DATA)
    umount(DATA)
    mount("/dev/vdc",DATA,"btrfs",MS_NOATIME,"compress=zstd:3")
    verify_start=time.monotonic()
    for spec in entries:
        path=stock/spec["path"]
        require(path.stat().st_size==spec["bytes"] and sha(path)==spec["sha256"],"native Btrfs hash mismatch")
    return stock,time.monotonic()-verify_start


def read_trial(entries, stock):
    probes=list(ranges(entries))
    warm={"erofs":[],"stock":[]}
    for n,probe in enumerate(probes):
        roots=[("erofs",EROFS),("stock",stock)]
        require(read(EROFS,probe)==read(stock,probe),"warm range parity")
        if n%2:
            roots.reverse()
        for label,path in roots:
            start=time.monotonic_ns()
            read(path,probe)
            warm[label].append(time.monotonic_ns()-start)
    cold={}
    for label,root,dev in (("erofs",EROFS,"vdb"),("stock",stock,"vdc")):
        sync(DATA)
        Path("/proc/sys/vm/drop_caches").write_text("3\n")
        before=meter(dev)
        values=[]
        hashes=[]
        for probe in probes:
            start=time.monotonic_ns()
            data=read(root,probe)
            values.append(time.monotonic_ns()-start)
            hashes.append(hashlib.sha256(data).hexdigest())
        cold[label]=dict(**percentiles(values),io=delta(before,meter(dev)),hashes=hashes)
    require(cold["erofs"].pop("hashes")==cold["stock"].pop("hashes"),"cold range parity")
    return dict(warm={k:percentiles(v) for k,v in warm.items()},cold_guest_cache_dropped=cold,
                warm_verified=1024,cold_verified=1024)


def overlay(entries):
    path=next(e["path"] for e in entries if "libmemchr-" in e["path"] and e["path"].endswith(".rlib"))
    folder=Path(path).parts[0]
    rel=Path(path).relative_to(folder)
    lower=EROFS/folder
    checked=sha(lower/rel)
    original_bytes=(lower/rel).read_bytes()
    roots=[]
    evidence=[]
    for n in range(2):
        lab=DATA/f"overlay-{n}"
        lab.mkdir()
        upper,work,merged=(lab/name for name in ("upper","work","merged"))
        for directory in (upper,work,merged):
            directory.mkdir()
        start=time.monotonic()
        mount("overlay",merged,"overlay",0,f"lowerdir={lower},upperdir={upper},workdir={work}")
        evidence.append(dict(mount_ms=(time.monotonic()-start)*1000))
        roots.append((upper,merged))
        require(sha(merged/rel)==checked,"overlay read mismatch")
        with (merged/rel).open("rb") as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as mm:
            require(hashlib.sha256(mm).hexdigest()==checked,"overlay mmap mismatch")
    version=run(RUSTC,"-Vv")
    require(version.returncode==0,"guest rustc")
    src=DATA/"probe.rs"
    src.write_text('extern crate memchr; fn main(){println!("{}",memchr::memchr(98,b"abc").unwrap());}\n')
    artifact=roots[0][1]/rel
    exe=DATA/"linked-app"
    exact=run(RUSTC,src,"--extern",f"memchr={artifact}","-L",f"dependency={artifact.parent}","-o",exe)
    exact_evidence=dict(exit_code=exact.returncode)
    if exact.returncode==0:
        product=run(exe)
        require(product.returncode==0 and product.stdout.strip()=="1","link product mismatch")
        exact_evidence["app_output"]="1"
    elif "E0514" in exact.stderr:
        exact_evidence["failure"]="E0514 (compiler metadata version mismatch)"
    else:
        exact_evidence["diagnostic"]=exact.stderr.replace(str(DATA),"<guest>")[:1200]
    src.write_text('fn main(){let b=include_bytes!(env!("ARTIFACT"));println!("{} {}",b.len(),b[0]);}\n')
    embed=run(RUSTC,src,"-o",exe,extra={"ARTIFACT":str(artifact)})
    require(embed.returncode==0,"compiler include_bytes: "+embed.stderr)
    product=run(exe)
    require(product.returncode==0 and product.stdout.strip()==f"{len(original_bytes)} {original_bytes[0]}","compiler mmap/read product mismatch")
    for n,(upper,merged) in enumerate(roots):
        before=allocation()
        start=time.monotonic()
        with (merged/rel).open("r+b") as f:
            f.seek(31)
            f.write(bytes([original_bytes[31]^(n+1)]))
            f.flush()
            os.fsync(f.fileno())
        (merged/rel).chmod(0o600 if n==0 else 0o640)
        sync(DATA)
        evidence[n].update(copy_up_write_ms=(time.monotonic()-start)*1000,
                           file_bytes=(upper/rel).stat().st_size,
                           file_st_blocks_bytes=(upper/rel).stat().st_blocks*512,
                           allocation_growth=delta(before,allocation()))
    a,b=[merged/rel for _,merged in roots]
    require(sha(lower/rel)==checked and len({sha(a),sha(b),checked})==3,"private overlay writes")
    require(a.stat().st_mode&0o777==0o600 and b.stat().st_mode&0o777==0o640
            and (lower/rel).stat().st_mode&0o777==0o644,"private overlay mode")
    for _,merged in reversed(roots):
        umount(merged)
    return dict(representative_path=rel.as_posix(),expected_bytes=len(original_bytes),original_sha256=checked,
                warm_mmap=True,private_writes_and_modes=True,overlays=evidence,
                rustc=version.stdout.strip(),normal_extern_link=exact_evidence,
                include_bytes_compile_and_run=product.stdout.strip())


def main():
    require(os.getpid()==1,"guest only")
    mount("proc","/proc","proc")
    mount("sysfs","/sys","sysfs")
    if not Path("/dev/vdb").exists():
        mount("devtmpfs","/dev","devtmpfs")
    module("/bench/erofs.ko")
    module("/bench/overlay.ko")
    EROFS.mkdir()
    mount("/dev/vdb",EROFS,"erofs",MS_RDONLY|MS_NOATIME)
    mount("/dev/vdc",DATA,"btrfs",MS_NOATIME,"compress=zstd:3")
    entries=json.loads(Path("/bench/expected.json").read_text())
    require(len(entries)==1480 and sum(r["bytes"] for r in entries)==2661710220,"fixture scope")
    verify_s=verify_mount(entries)
    print(f"verified {len(entries)} EROFS artifacts",flush=True)
    empty=allocation()
    start=time.monotonic()
    stock,stock_verify_s=baseline(entries)
    native=allocation()
    stock_cost=time.monotonic()-start
    print("verified Btrfs stock and retained allocation",flush=True)
    reads=read_trial(entries,stock)
    print("verified warm and guest-cache-dropped ranges",flush=True)
    overlays=overlay(entries)
    result=dict(kernel=os.uname().release,verified=1480,logical_bytes=2661710220,
                native_erofs_verify_s=verify_s,stock=dict(allocation_growth=delta(empty,native),
                setup_and_verify_s=stock_cost,verify_s=stock_verify_s),reads=reads,overlay=overlays,
                mounts=[line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                        if " /sealed " in line or " /fixture " in line])
    umount(EROFS)
    umount(DATA)
    print("KERNEL_EROFS "+json.dumps(result,separators=(",",":")),flush=True)


if __name__=="__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
    finally:
        LIB.reboot(0x4321fedc)
