"""Compare installed package and generated data in three native Btrfs worktrees."""
import argparse
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import random
import resource
import shutil
import struct
import subprocess
import tarfile
import tempfile
import time

HEADER = struct.Struct("=QQIIII")
EXTENT = struct.Struct("=QQQQQIIII")


def extent_union(paths):
    intervals = []
    for path in paths:
        with path.open("rb") as f:
            data = bytearray(HEADER.size + EXTENT.size * 256)
            HEADER.pack_into(data, 0, 0, 2**64 - 1, 1, 0, 256, 0)
            fcntl.ioctl(f, 0xc020660b, data, True)
        count = HEADER.unpack_from(data)[3]
        extents = [EXTENT.unpack_from(data, HEADER.size + i * EXTENT.size) for i in range(count)]
        if not extents or not extents[-1][5] & 1 or any(not e[1] or e[5] & ~0x2001 for e in extents):
            raise ValueError("unqualified FIEMAP data")
        intervals.extend((e[1], e[1] + e[2]) for e in extents)
    union = []
    for left, right in sorted(intervals):
        if union and union[-1][1] >= left:
            union[-1][1] = max(union[-1][1], right)
        else:
            union.append([left, right])
    return sum(right - left for left, right in union)


def trial(base, backend, helper, bun):
    base.mkdir()
    subprocess.run(["chattr", "+m", base], check=True)
    env = dict(PATH="/usr/bin:/bin", HOME=str(base), BUN_INSTALL_CACHE_DIR=str(base/"cache"),
               TMPDIR=str(base/"tmp"), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    (base/"tmp").mkdir()
    def run(*cmd, cwd=base):
        return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, check=True, timeout=90).stdout
    def git(tree, *args):
        return run("git", "-C", tree, "-c", "user.name=fixture", "-c", "user.email=a@example.invalid", *args)
    def timed(operation):
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.monotonic()
        value = operation()
        elapsed = time.monotonic()-start
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
        return value, dict(wall=elapsed, child_cpu=cpu)
    repo = base/"main"
    run("git", "init", "-q", repo)
    data = random.Random(4077).randbytes(1<<20)
    package = b'{"name":"fixture-pkg","version":"1.0.0","main":"index.js"}'
    with tarfile.open(repo/"public-pkg.tar", "w") as archive:
        for name, value in [("asset.bin", data), ("index.js", b'module.exports = 42;\n'), ("package.json", package)]:
            info = tarfile.TarInfo("package/" + name)
            info.size = len(value)
            archive.addfile(info, io.BytesIO(value))
    (repo/"package.json").write_text(json.dumps(dict(name="fixture", dependencies={"fixture-pkg":"file:./public-pkg.tar"})))
    (repo/".gitignore").write_text("node_modules/\n")
    flags=[bun, "install", "--linker", "isolated", "--offline", "--ignore-scripts", "--registry", "http://127.0.0.1:9"]
    if backend != "default":
        flags += ["--backend", backend]
    run(*flags,cwd=repo)
    git(repo,"add",".")
    git(repo,"commit","-qm","public offline package")
    trees=[]
    installs=[]
    payloads=[]
    for i in range(3):
        tree=base/("worktree"+str(i))
        git(repo,"worktree","add","-q","--detach",tree)
        _, timing=timed(lambda: run(*flags,"--frozen-lockfile",cwd=tree))
        installs.append(timing)
        paths=list((tree/"node_modules/.bun").glob("*/node_modules/fixture-pkg/asset.bin"))
        assert len(paths)==1 and paths[0].read_bytes()==data
        assert run(bun,"-e","if(require('fixture-pkg')!==42)process.exit(1)",cwd=tree)==b''
        assert git(tree,"status","--porcelain")==b''
        trees.append(tree)
        payloads.append(paths[0])
    relative=payloads[0].relative_to(trees[0])
    assert all(p.relative_to(root)==relative for p,root in zip(payloads,trees))
    # Independent post-install outputs. A same-size differing file and a reflink
    # control ensure kernel acceptance and physical savings are distinguished.
    groups = {"installed":payloads}
    for name in ("generated.bin","unequal.bin","precloned.bin"):
        paths=[p.with_name(name) for p in payloads]
        for i, p in enumerate(paths):
            if name=="precloned.bin" and i:
                run("cp","--reflink=always","--",paths[0],p)
            else:
                p.write_bytes(data if name!="unequal.bin" else bytes([i])+data[1:])
        groups[name]=paths
    rows={}
    for name, paths in groups.items():
        expected = [hashlib.sha256(p.read_bytes()).digest() for p in paths]
        before = extent_union(paths)
        stats=[(p.stat().st_ino, p.stat().st_nlink) for p in paths]
        attrs=lambda p:(p.stat().st_ino, p.stat().st_mode, p.stat().st_mtime_ns, p.stat().st_size)
        metadata=[attrs(p) for p in paths]
        reports, perf=timed(lambda:[json.loads(run(helper,trees[0],tree,paths[0].relative_to(trees[0]))) for tree in trees[1:]])
        after = extent_union(paths)
        assert [attrs(p) for p in paths]==metadata and [hashlib.sha256(p.read_bytes()).digest() for p in paths]==expected
        target=paths[-1]
        with target.open("r+b") as f:
            old=f.read(1); f.seek(0); f.write(bytes([old[0]^1]))
        peer_digest=hashlib.sha256(paths[0].read_bytes()).digest()
        isolated=peer_digest==expected[0]
        assert isolated == (stats[0][0]!=stats[-1][0])
        if name=="generated.bin":
            assert before==3*len(data) and after==len(data) and isolated
        elif name=="unequal.bin":
            assert after==before and all(r["accepted"]==0 for r in reports)
        elif name=="precloned.bin":
            assert before==after==len(data) and isolated
        assert all(git(tree,"status","--porcelain")==b'' for tree in trees)
        rows[name]=dict(before=before,after=after,distinct_inodes=len(set(x[0] for x in stats)),
                        initial_links=[x[1] for x in stats],isolated=isolated,ioctls=reports,timing=perf)
    return dict(backend=backend,installs=installs,groups=rows,bytes_per_file=len(data))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--helper",type=Path,required=True)
    parser.add_argument("--scratch",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    bun=shutil.which("bun")
    assert bun
    helper=args.helper.resolve(strict=True)
    result=dict(bun=subprocess.check_output([bun,"--version"],text=True).strip(),helper_sha256=hashlib.sha256(helper.read_bytes()).hexdigest(),runs=[])
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve()) as t:
        for i,backend in enumerate(["default","copyfile","copyfile","default"]):
            result["runs"].append(trial(Path(t)/str(i),backend,helper,bun))
            args.output.write_text(json.dumps(result,indent=2)+"\n")
