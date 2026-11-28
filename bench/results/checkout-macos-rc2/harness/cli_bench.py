"""Native three-way paired benchmark. Use a new private directory on APFS."""
import argparse
import hashlib
import itertools
import json
import os
import platform
import random
import resource
import stat
import subprocess as sp
import time
from pathlib import Path

GIT = Path("/opt/homebrew/bin/git")
ORDER = list(itertools.permutations(("stock", "rc1", "candidate")))


def timed(cmd, env):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic_ns()
    p = sp.run(cmd, env=env, capture_output=True)
    end = time.monotonic_ns()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if p.returncode:
        raise RuntimeError((cmd, p.stdout[-1500:], p.stderr[-1500:]))
    return dict(wall_ms=(end-start)/1e6, user_ms=(after.ru_utime-before.ru_utime)*1000,
                sys_ms=(after.ru_stime-before.ru_stime)*1000,
                start_ns=start, end_ns=end), p.stdout


def manifest(repo, env):
    names = timed([GIT, "-C", repo, "ls-files", "-z"], env)[1].split(b"\0")[:-1]
    h = hashlib.sha256()
    total = 0
    for name in names:
        p = repo / os.fsdecode(name)
        mode = p.lstat().st_mode
        data = os.fsencode(os.readlink(p)) if stat.S_ISLNK(mode) else p.read_bytes()
        total += len(data)
        h.update(name + b"\0" + mode.to_bytes(4, "big") + hashlib.sha256(data).digest())
    return dict(files=len(names), bytes=total, sha256=h.hexdigest())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base", type=Path)
    ap.add_argument("mode", choices=["profile", "bench"])
    ap.add_argument("workload", choices=["small", "source", "assets"])
    ap.add_argument("--rounds", type=int, default=12)
    ap.add_argument("--candidate", type=Path, required=True)
    ap.add_argument("--matrix", type=Path)
    ap.add_argument("--second-status", action="store_true")
    ap.add_argument("--rc1", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    base = args.base.resolve()
    root = base / (args.out.stem+"-data")
    root.mkdir(mode=0o700)
    repo, target = root / "repo", root / "threads" / "new"
    target.parent.mkdir()
    home = root / "home"
    home.mkdir()
    bins = dict(stock=GIT, rc1=args.rc1.resolve() if args.rc1 else base/"release"/"strata-worktrees", candidate=args.candidate.resolve())
    orders = ORDER
    if args.matrix:
        bins.update({k:Path(v).resolve() for k,v in json.loads(args.matrix.read_text()).items()})
        del bins["candidate"]
        labels=list(bins)
        assert len(labels)==5
        rows=[[labels[(i+j)%5] for j in (0,1,4,2,3)] for i in range(5)]
        orders=rows+[list(reversed(row)) for row in rows]
    env = dict(PATH="/opt/homebrew/bin:/usr/bin:/bin", HOME=str(home), LANG="C", LC_ALL="C",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(home/".gitconfig"))
    run = lambda *cmd: timed(cmd, env)[1]
    git = lambda *cmd: run(GIT, "-C", repo, *cmd)
    run(GIT, "init", "-q", "-b", "main", repo)
    if args.workload=="source":
        run("/usr/bin/tar", "xzf", base/"t3-source.tgz", "-C", repo)
    else:
        rng = random.Random(109)
        count, size = (128, 131072) if args.workload=="small" else (512, 524288)
        for i in range(count):
            p = repo / f"d{i%32}" / f"f{i}"
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(rng.randbytes(size))
    git("add", "--force", ".")
    git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture")
    git("repack","-adq")
    git("branch","trial")
    # A live sibling exercises duplicate-registration detection in all timed trials.
    git("worktree", "add", "--detach", root/"sibling", "HEAD")
    expected = manifest(repo, env)
    victim = repo / ("pnpm-lock.yaml" if args.workload=="source" else "d0/f0")
    victim.write_bytes(b"dirty primary")
    result = dict(host=platform.node(), os=platform.platform(), git=run(GIT,"--version").decode().strip(),
                  fixture=expected, workload=args.workload, rounds=args.rounds, mode=args.mode,
                  binaries={k: hashlib.sha256(p.read_bytes()).hexdigest() for k,p in bins.items()},
                  warm=[], runs=[])
    envs = {}
    try:
        for arm in bins:
            ae = dict(env, STRATA_HOME=str(root/("state-"+arm)), STRATA_TRACE=str(root/(arm+".hits")))
            envs[arm]=ae
            if arm=="stock":
                continue
            timed([bins[arm], "register", repo], ae)
        for warm_trial in range(6 if args.mode=="bench" else 1):
            arms = [a for a in bins if a!="stock"]
            if warm_trial % 2: arms.reverse()
            for arm in arms:
                ae = envs[arm]
                if warm_trial:
                    timed([bins[arm], "clear-seeds"], ae)
                met, out = timed([bins[arm], "warm"], ae)
                assert b"true" in out, out
                result["warm"].append(dict(arm=arm, trial=warm_trial+1, **met))
        for i in range(args.rounds):
            order=orders[i%len(orders)]
            for arm in order:
                ae=envs[arm]
                profile = args.mode=="profile"
                suffix = f"{arm}-{i}"
                if profile:
                    trace = root/(suffix+".trace")
                    run(GIT, "config", "--global", "trace2.eventTarget", str(trace))
                    ae=dict(ae, STRATA_PHASES=str(root/(suffix+".phases")),
                            DYLD_INSERT_LIBRARIES=str(base/"events.dylib"))
                hit=Path(ae["STRATA_TRACE"])
                before=hit.stat().st_size if hit.exists() else 0
                cmd=[bins[arm]] if arm=="stock" else [bins[arm],"dispatch",GIT]
                # T3 creates the named branch first, then attaches the worktree.
                create,stdout=timed([*cmd, "-C",repo,"-c","checkout.workers=0","worktree","add","--",target,"trial"],ae)
                if profile:
                    run(GIT,"config","--global","--unset","trace2.eventTarget")
                after=hit.stat().st_size if hit.exists() else 0
                assert (after>before)==(arm!="stock"), (arm, "unexpected route")
                idx=Path(git("rev-parse","--git-path","worktrees/new/index").decode().strip())
                if not idx.is_absolute(): idx=repo/idx
                if arm!="stock":
                    data=idx.read_bytes()
                    assert data[:4]==b"DIRC" and data[12:36]==bytes(24), "stat cache was prefilled"
                status,changed=timed([GIT,"-C",target,"status","--porcelain"],env)
                assert not changed
                second_status = None
                if args.second_status:
                    second_status, again = timed([GIT,"-C",target,"status","--porcelain"],env)
                    assert not again
                assert run(GIT,"-C",target,"symbolic-ref","HEAD").strip()==b"refs/heads/trial"
                assert run(GIT,"-C",target,"rev-parse","ORIG_HEAD")==git("rev-parse","HEAD")
                assert manifest(target,env)==expected
                edit=target/victim.relative_to(repo)
                data=bytearray(edit.read_bytes())
                data[0]^=1
                edit.write_bytes(data)
                assert run(GIT,"-C",target,"status","--porcelain")
                assert victim.read_bytes()==b"dirty primary"
                assert (root/"sibling"/victim.relative_to(repo)).read_bytes()!=data
                git("worktree","remove","--force",target)
                row=dict(trial=i+1, position=order.index(arm)+1,arm=arm,create=create,first_status=status,
                         seed_hit=(after>before),stdout=stdout.decode().strip())
                if second_status is not None:
                    row["second_status"] = second_status
                if profile:
                    raw = [json.loads(l) for l in trace.read_text().splitlines()]
                    # The optional git config --unset command can trace itself. Exclude it.
                    skip = {e["sid"] for e in raw if e["event"]=="start" and "--unset" in e["argv"]}
                    row["trace2"]=[e for e in raw if e["sid"] not in skip]
                    phases=root/(suffix+".phases")
                    if phases.exists(): row["phases"]=phases.read_text().splitlines()
                result["runs"].append(row)
                args.out.write_text(json.dumps(result,indent=2)+"\n")
            print(args.workload,args.mode,i+1,flush=True)
    finally:
        for arm in envs:
            if arm!="stock": timed([bins[arm], "clear-seeds"],envs[arm])


if __name__=="__main__":
    main()
