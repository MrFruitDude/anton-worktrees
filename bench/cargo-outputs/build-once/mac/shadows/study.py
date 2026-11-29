"""Compare private APFS UDIF shadows to ordinary copies and native APFS clones."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import mmap
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import tempfile
import time
import tomllib

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cache_trial_mac import SYSTEM_PATH, clone_id, digest

HDI = "/usr/bin/hdiutil"
DISKUTIL = "/usr/sbin/diskutil"
PAYLOAD_FILES = (".gitignore","Cargo.toml","Cargo.lock","src/main.rs","probe.sh","target/app","target/zerocopy.rlib")
DEPENDENCY_SHA = "cba8a86aee14fc8cc6c208af60854b3d4ab7185a9a369a12c648faa2716ff42a"
TRACKED = PAYLOAD_FILES[:5]


def run(*argv, env=None, cwd=None):
    p = subprocess.run(argv, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=env, cwd=cwd, timeout=150)
    if p.returncode:
        raise RuntimeError(f"{argv[0]} exit {p.returncode}: {p.stderr.decode(errors='replace')}")
    return p.stdout


def measure(fn):
    start = time.monotonic_ns()
    result = fn()
    return result, round((time.monotonic_ns()-start)/1e6, 3)


def allocation(path):
    s = path.stat()
    return dict(logical=s.st_size, allocated=s.st_blocks*512)


def scan(root):
    return {name:dict(**allocation(root/name), inode=(root/name).stat().st_ino,
                      clone=clone_id(root/name), sha256=digest(root/name)) for name in PAYLOAD_FILES}


def unique_data(files):
    data = {}
    for tree in files:
        for recorded in tree.values():
            token = recorded["clone"].get("id",0)
            assert token > 0
            data[token] = recorded["allocated"]
    return sum(data.values())


def mounted_device(mount):
    entries = plistlib.loads(run(HDI,"info","-plist"))["images"]
    found = [(row,entry) for row in entries for entry in row.get("system-entities",[])
             if Path(entry.get("mount-point","/")).resolve()==mount]
    if not found:
        return None,None
    [pair] = found
    entry,volume = pair
    return entry,volume["dev-entry"]


@contextmanager
def attached(image, mount, shadow=None, readonly=False):
    mount.mkdir(exist_ok=True)
    args = [HDI,"attach","-plist","-nobrowse","-mountpoint",mount]
    if shadow is not None:
        args.extend(["-shadow",shadow])
    if readonly:
        args.append("-readonly")
    try:
        native,elapsed = measure(lambda: run(*args,image))
        reply = plistlib.loads(native)
        [device] = [r["dev-entry"] for r in reply["system-entities"]
                    if r.get("mount-point")==str(mount)]
        record = plistlib.loads(run(DISKUTIL,"info","-plist",mount))
        entry, bound = mounted_device(mount)
        assert bound == device and Path(entry["image-path"]).resolve()==image
        if shadow is not None:
            assert Path(entry["shadow-path"]).resolve()==shadow
        read_only = bool(os.statvfs(mount).f_flag & os.ST_RDONLY)
        assert read_only == readonly
        yield dict(ms=elapsed, device=device, volume_uuid=record.get("VolumeUUID"),
                   host_dev=mount.stat().st_dev, read_only=read_only,
                   shadow_bound=shadow is not None)
    finally:
        entry,device=mounted_device(mount)
        if entry is not None:
            assert Path(entry["image-path"]).resolve()==image
            run(HDI,"detach",mount)
            assert mounted_device(mount)==(None,None)


def mapped(path):
    with path.open("rb") as handle, mmap.mmap(handle.fileno(),0,access=mmap.ACCESS_READ) as view:
        return hashlib.sha256(view).hexdigest()


def fixture(root,args,env):
    repo, payload = root/"repo", root/"payload"
    run("git","init","-qb","main",repo,env=env)
    (repo/"src").mkdir()
    (repo/"Cargo.toml").write_text('[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n[dependencies]\nzerocopy="=0.8.66"\n')
    (repo/"src/main.rs").write_text('use zerocopy::IntoBytes; fn main(){println!("{}",[98u8,99].as_bytes()[0]);}\n')
    (repo/".gitignore").write_text("/target/\n")
    (repo/"probe.sh").write_text("#!/bin/sh\nprintf 'fixture\\n'\n")
    run("cargo","generate-lockfile","--offline",cwd=repo,env=env)
    lock=tomllib.loads((repo/"Cargo.lock").read_text())["package"]
    assert any(r["name"]=="zerocopy" and r["checksum"]==DEPENDENCY_SHA for r in lock)
    run("git","add",".",cwd=repo,env=env)
    run("git","-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm","Fixture",cwd=repo,env=env)
    _,build_ms=measure(lambda:run("cargo","build","--release","--locked","--offline",env=env,cwd=repo))
    (payload/"src").mkdir(parents=True)
    (payload/"target").mkdir()
    for rel in TRACKED:
        shutil.copy2(repo/rel,payload/rel)
    shutil.copy2(repo/"target/release/app",payload/"target/app")
    [lib]=(repo/"target/release/deps").glob("libzerocopy-*.rlib")
    shutil.copy2(lib,payload/"target/zerocopy.rlib")
    return repo,payload,build_ms


def exercise(repo, roots, env, expected, on_registered=None):
    def git(*argv, cwd=repo):
        return run("git",*argv,cwd=cwd,env=env).decode().strip()
    def status(path):
        return git("status","--porcelain=v1","--untracked-files=all",cwd=path)
    def register(root):
        path=root/"registered"
        git("worktree","add","--detach","--no-checkout",path,"HEAD")
        for f in (root/"payload").iterdir():
            f.rename(path/f.name)
        (root/"payload").rmdir()
        git("read-tree","HEAD",cwd=path)
        return path
    paths,rows=[],[]
    for root in roots:
        path,register_ms=measure(lambda:register(root))
        first,status_ms=measure(lambda:status(path))
        assert first==""
        assert path in {Path(line.removeprefix("worktree ")) for line in git("worktree","list","--porcelain").splitlines() if line.startswith("worktree ")}
        paths.append(path)
        rows.append(dict(register_ms=register_ms,status_ms=status_ms,
                         app_output=run(path/"target/app",env=env,cwd=path).decode().strip()))
        assert rows[-1]["app_output"]=="98"
    admin = [allocation(f) for f in (repo/".git/worktrees").rglob("*") if f.is_file()]
    git_admin = dict(regular_files=len(admin), logical=sum(r["logical"] for r in admin),
                     allocated=sum(r["allocated"] for r in admin))
    if on_registered:
        on_registered()
    for path,row in zip(paths,rows):
        for rel in ("target/zerocopy.rlib","target/app"):
            _,first=measure(lambda:mapped(path/rel))
            value,warm=measure(lambda:mapped(path/rel))
            assert value==expected[rel]["sha256"]
            row[rel]=dict(first_mmap_ms=first,warm_mmap_ms=warm)
    def edit(path, marker):
        with (path/"target/zerocopy.rlib").open("r+b") as f:
            f.write(marker)
            f.flush()
            os.fsync(f.fileno())
        main=path/"src/main.rs"
        with main.open("a") as f:
            f.write("\n// "+marker.decode()+"\n")
        script=path/"probe.sh"
        script.chmod(0o755 if marker==b"a" else 0o744)
        with script.open("rb") as f:
            os.fsync(f.fileno())
        return digest(path/"target/zerocopy.rlib")
    with ThreadPoolExecutor(2) as pool:
        edits=list(pool.map(edit,paths,(b"a",b"b")))
    assert len(set(edits+[expected["target/zerocopy.rlib"]["sha256"]]))==3
    a,b=paths
    assert (a/"src/main.rs").read_text().endswith("// a\n")
    assert (b/"src/main.rs").read_text().endswith("// b\n")
    assert stat.S_IMODE((a/"probe.sh").stat().st_mode)==0o755
    assert stat.S_IMODE((b/"probe.sh").stat().st_mode)==0o744
    for path,row in zip(paths,rows):
        row["edited_status"]=status(path)
        assert row["edited_status"]=="M probe.sh\n M src/main.rs"
        git("restore","--","probe.sh","src/main.rs",cwd=path)
        assert status(path)==""
        moved=path.parent/"moved"
        _,row["move_ms"]=measure(lambda:git("worktree","move",path,moved))
        assert status(moved)=="" and not path.exists()
        assert git("rev-parse","--show-toplevel",cwd=moved)==str(moved)
        _,row["remove_ms"]=measure(lambda:git("worktree","remove",moved))
        assert not moved.exists()
    assert git("worktree","list","--porcelain").count("worktree ")==1 and status(repo)==""
    return dict(worktrees=rows, common_git_admin_files_at_registration=git_admin)


def study(root,args):
    homes=root/"home"
    homes.mkdir()
    registry=root/"registry"
    shutil.copytree(args.registry,registry)
    env=dict(PATH=f"{args.cargo.parent}:{SYSTEM_PATH}",HOME=str(homes),CARGO_HOME=str(registry),
             GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",LANG="C")
    repo,payload,build_ms=fixture(root,args,env)
    expected=scan(payload)
    report=dict(host_macos=run("/usr/bin/sw_vers","-productVersion").decode().strip(),
                cpu=run("/usr/sbin/sysctl","-n","machdep.cpu.brand_string").decode().strip(),
                git=run("git","--version",env=env).decode().strip(),
                cargo=run("cargo","--version",env=env).decode().strip(),
                fixture_build_ms=build_ms,payload=expected,control={})
    for arm in ("ordinary","clone"):
        start=time.monotonic_ns()
        roots=[root/f"{arm}-{i}" for i in (0,1)]
        for dest in roots:
            dest.mkdir()
            if arm=="ordinary":
                shutil.copytree(payload,dest/"payload",copy_function=shutil.copyfile)
                for rel in PAYLOAD_FILES:
                    shutil.copystat(payload/rel,dest/"payload"/rel)
            else:
                run("/bin/cp","-cRp",payload,dest/"payload")
        prep_ms=round((time.monotonic_ns()-start)/1e6,3)
        evidence=[scan(d/"payload") for d in roots]
        for rel,source in expected.items():
            targets=[files[rel] for files in evidence]
            assert all(item["sha256"]==source["sha256"] for item in targets)
            assert len({source["inode"],*(item["inode"] for item in targets)})==3
            assert len({source["clone"]["id"],*(item["clone"]["id"] for item in targets)})==(1 if arm=="clone" else 3)
        report["control"][arm]=dict(prep_ms=prep_ms,
            distinct_payload_bytes=unique_data(evidence), distinct_payload_with_donor_bytes=unique_data([expected,*evidence]),
            files=evidence,behavior=exercise(repo,roots,env,expected))
    args.output.write_text(json.dumps(report,indent=2)+"\n")
    staging,base=root/"base.sparseimage",root/"base.dmg"
    start=time.monotonic_ns()
    run(HDI,"create","-quiet","-size","128m","-fs","APFS","-type","SPARSE","-volname","CargoShadowLab",staging)
    with attached(staging,root/"base-mount") as base_init:
        mount=root/"base-mount"
        (mount/".metadata_never_index").touch()
        (mount/".fseventsd").mkdir(exist_ok=True)
        (mount/".fseventsd/no_log").touch()
        shutil.copytree(payload,mount/"payload")
    _,convert_ms=measure(lambda:run(HDI,"convert",staging,"-format","UDZO","-o",base))
    prepare_ms=round((time.monotonic_ns()-start)/1e6,3)
    staging.unlink()
    base_sha=digest(base)
    mounts=[root/f"shadow-{i}" for i in (0,1)]
    shadows=[root/f"private-{i}.shadow" for i in (0,1)]
    def storage():
        return {p.name:allocation(p) for p in [base,*shadows] if p.exists()}
    phase={}
    with attached(base,mounts[0],shadows[0]) as a:
        with attached(base,mounts[1],shadows[1]) as b:
            assert a["device"]!=b["device"] and a["host_dev"]!=b["host_dev"]
            phase["mounted_before_git"]=storage()
            assert all(digest(m/"payload"/"target/zerocopy.rlib")==expected["target/zerocopy.rlib"]["sha256"] for m in mounts)
            behavior=exercise(repo,mounts,env,expected,
                              on_registered=lambda:phase.update(after_registration=storage()))
            for i,m in enumerate(mounts):
                (m/"persistence-marker").write_text(f"private writer {i}")
            phase["after_edits_move_remove"]=storage()
    phase["after_first_detach"]=storage()
    warm=[]
    with attached(base,mounts[0],shadows[0]) as reopened_a:
        with attached(base,mounts[1],shadows[1]) as reopened_b:
            for i,m in enumerate(mounts):
                assert (m/"persistence-marker").read_text()==f"private writer {i}"
                (m/"persistence-marker").unlink()
                assert not (m/"payload").exists() and not (m/"moved").exists() and not (m/"registered").exists()
            warm=[reopened_a,reopened_b]
    with attached(base,root/"readonly-mount",readonly=True):
        assert not (root/"readonly-mount"/"persistence-marker").exists()
        assert all(digest(root/"readonly-mount"/"payload"/rel)==r["sha256"] for rel,r in expected.items())
    assert digest(base)==base_sha
    phase["final"]=storage()
    report["shadow"]=dict(base_prepare_ms=prepare_ms,conversion_ms=convert_ms,base_sha256=base_sha,
                          base_unchanged_after_shadow_mutations=True,first_attach=[a,b],warm_attach=warm,
                          persisted_removal=True, independent_writes_survived_reopen=True,storage=phase,behavior=behavior)
    args.output.write_text(json.dumps(report,indent=2)+"\n")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("cargo","registry","parent","output"):
        parser.add_argument("--"+key,type=Path,required=True)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as tmp:
        study(Path(tmp),args)


if __name__=="__main__":
    main()
