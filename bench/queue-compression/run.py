"""Run counterbalanced sequential networkless KVM guests and compare native SQLite file properties."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile

HERE=Path(__file__).resolve().parent
BENCH=HERE.parent
sys.path.insert(0,str(BENCH))
import device_io as dio
import workload as w


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def source_snapshot(path, root, tmp):
    before = sha(path)
    sidecars = lambda: sorted(p.name for p in path.parent.glob(path.name+"-*"))
    side_before = sidecars()
    snapshot = root/"input.sqlite3"
    w.backup(path,snapshot)
    with closing(w.connect(snapshot,True)) as c:
        shape = dict(files=c.execute("SELECT count(*) FROM files").fetchone()[0],
                     roots=c.execute("SELECT count(*) FROM roots").fetchone()[0],
                     user_version=c.execute("PRAGMA user_version").fetchone()[0],
                     page_size=c.execute("PRAGMA page_size").fetchone()[0],
                     journal=c.execute("PRAGMA journal_mode").fetchone()[0],
                     synchronous=c.execute("PRAGMA synchronous").fetchone()[0])
    assert shape["files"] == w.COUNTS and shape["journal"]=="delete"
    initial = w.fingerprint(snapshot)
    assert w.fingerprint(path)==initial and sha(path)==before and sidecars()==side_before
    reference=tmp/"reference.sqlite3"
    shutil.copyfile(snapshot,reference)
    expected=dict(initial=initial,query=w.query(reference))
    with closing(w.connect(reference)) as c:
        w.update(c)
    expected["updated"]=w.fingerprint(reference)
    w.reindex(reference,w.source_entries(snapshot))
    expected["reindexed"]=w.fingerprint(reference)
    assert len({expected[k] for k in ("initial","updated","reindexed")}) == 3
    (root/"expected.json").write_text(json.dumps(expected))
    return dict(source_sha256=before,bytes=path.stat().st_size,backup_sha256=sha(snapshot),
                source_name=path.name,source_sidecars=side_before,expected=expected,**shape)


def stage(root):
    for sub in ("proc","sys","dev","tmp","fixture","bench","bin"):
        (root/sub).mkdir(parents=True)
    for name,target in ((sys.executable,"/usr/bin/python3"),(shutil.which("sh"),"/bin/sh"),
                         (shutil.which("sqlite3"),"/usr/bin/sqlite3")):
        dio.stage_binary(root,name,target)
    lib=Path(sysconfig.get_path("stdlib"))
    skip={"site-packages","__pycache__","test","tests","idlelib","ensurepip"}
    for path in lib.rglob("*"):
        if skip.intersection(path.relative_to(lib).parts) or path.suffix not in {".so",".py"}:
            continue
        if path.suffix==".so":
            dio.stage_binary(root,str(path))
        else:
            dst=root/path.relative_to("/")
            dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(path,dst)
    for script in (HERE/"guest.py",HERE/"workload.py",BENCH/"device_io.py",BENCH/"worktree_io.py"):
        shutil.copy2(script,root/"bench")
    (root/"queue-vm").touch()
    init=root/"init"
    init.write_text("#!/bin/sh\nPATH=/usr/bin:/bin\nexport PATH\nexec /usr/bin/python3 -B /bench/guest.py\n")
    init.chmod(0o755)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for key in ("source","qemu","bios-dir","kernel","output"):
        ap.add_argument("--"+key,type=Path,required=True)
    ap.add_argument("--volumes", nargs="+", choices=["plain","zstd","zstd_parent_m"],
                    default=["plain","zstd","zstd_parent_m"])
    a=ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="private-queue-kvm-") as name:
        tmp=Path(name)
        root=tmp/"root"
        stage(root)
        provenance=source_snapshot(a.source,root,tmp)
        result=dict(snapshot=provenance,kernel_sha256=sha(a.kernel),
                    harness_sha256={p.name:sha(p) for p in (Path(__file__),HERE/"workload.py",HERE/"guest.py",BENCH/"device_io.py",BENCH/"worktree_io.py")},
                    sqlite_shell=subprocess.check_output(["sqlite3","--version"],text=True).strip(),runs=[])
        boot=tmp/"root.ext4"
        dio.create_disk(boot,1<<30,"mkfs.ext4","-q","-F","-d",root)
        for pair in range(2):
            volumes=a.volumes if pair==0 else a.volumes[::-1]
            for volume in volumes:
                props=("default","zstd") if (pair + (volume=="zstd"))%2==0 else ("zstd","default")
                for prop in props:
                    disk=tmp/"test.btrfs"
                    dio.create_disk(disk,1<<30,"mkfs.btrfs","-q","-f","-d","single","-m","dup")
                    argv=[a.qemu,"-L",a.bios_dir,"-enable-kvm","-cpu","host","-m","1024","-smp","2",
                          "-display","none","-nodefaults","-nic","none","-serial","stdio","-no-reboot",
                          "-kernel",a.kernel,"-drive",f"file={boot},format=raw,if=virtio,snapshot=on",
                          "-drive",f"file={disk},format=raw,if=virtio,cache=none",
                          "-append","root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 "
                          f"pair={pair} property={prop} volume={volume} fallback={int(not result['runs'])}"]
                    print("Starting",pair,volume,prop,flush=True)
                    proc=subprocess.run(argv,text=True,errors="replace",stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT,timeout=360)
                    m=re.search(r"^RESULT (\{[^\n]+\})",proc.stdout,re.M)
                    if proc.returncode or not m:
                        raise RuntimeError(proc.stdout[-5000:])
                    row=json.loads(m[1])
                    assert (row["pair"],row["property"],row["volume"])==(pair,prop,volume)
                    if prop=="zstd":
                        assert all(v=="zstd" for v in row["property_after_remount"].values())
                    result["runs"].append(row)
                    dio.save(a.output,result)
                    disk.unlink()
        if sha(a.source)!=provenance["source_sha256"]:
            raise RuntimeError("source changed during study")
        result["source_sha256_after"]=sha(a.source)
        result["source_sidecars_after"]=sorted(p.name for p in a.source.parent.glob(a.source.name+"-*"))
        assert result["source_sidecars_after"]==provenance["source_sidecars"]
        dio.save(a.output,result)


if __name__=="__main__":
    main()
