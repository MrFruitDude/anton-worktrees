"""On macOS. Place sibling apfs-multirev, t3-page-holdout and product bench on PYTHONPATH."""
import argparse, contextlib, hashlib, json, os, platform, tempfile, time
from pathlib import Path
from types import SimpleNamespace
from bench import GIT, capacity, fixture, git, require, run
from pages import Probe, change, clean_env, mapping
from holdout import PrivateImage, connection, port, service, verify, wait
from t3_page import stable_streams

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def elapsed(op):
    start=time.perf_counter_ns()
    value=op()
    return value,(time.perf_counter_ns()-start)/1e6

@contextlib.contextmanager
def rpc_client(args, repo, profile, env, area, native):
    p=port()
    url=f"http://127.0.0.1:{p}"
    cmd=[args.t3,"--host","127.0.0.1","--port",str(p),"--base-dir",profile,
         "--no-browser","--auto-bootstrap-project-from-cwd","--log-level","error"]
    with service(cmd,area/"server.log",repo,env) as server:
        desc=wait(url+"/.well-known/t3/environment",server)
        require(desc["capabilities"]["fastWorktreeCheckout"],"missing native cache")
        scopes=["source-control:write","filesystem:read","orchestration:read","settings:write"]
        token=run(args.t3,"auth","session","issue","--base-dir",profile,"--ttl","10m","--token-only",
                  *(x for s in scopes for x in ["--scope",s]),env=env).decode().strip()
        with connection(args,env,p,token) as (rpc,_):
            rpc("server.updateSettings",{"patch":{"fastWorktreeCheckout":native}})
            require(rpc("server.getSettings",{})[2]["fastWorktreeCheckout"]==native,"cache setting")
            yield rpc

def trial(args, area, origin, revs, arm):
    area.mkdir()
    image=PrivateImage(area)
    try:
        image.attach()
        root=image.mount
        (root/".metadata_never_index").touch()
        (root/".fseventsd").mkdir(exist_ok=True)
        (root/".fseventsd/no_log").touch()
        empty=image.sample()
        rpc_mode=arm.startswith("rpc")
        native=arm=="rpc-native"
        direct=arm.endswith("direct")
        profile=root/"profile"
        home=area/"home";home.mkdir()
        stub=area/"stub";stub.mkdir()
        launchctl=stub/"launchctl"
        launchctl.write_text("#!/bin/sh\ncase \"$1\" in print) exit 113;; bootstrap|bootout) exit 0;; *) exit 99;; esac\n")
        launchctl.chmod(0o755)
        env=clean_env(home)
        env.update(PATH=str(stub)+":"+env["PATH"],STRATA_HOME=str(root/"state"),STRATA_TRACE=str(area/"hits"),
                   SHELL="/bin/zsh",ZDOTDIR=str(home),T3CODE_HOME=str(profile),DO_NOT_TRACK="1")
        for n in ["CONFIG","DATA","STATE","CACHE"]: env["XDG_"+n+"_HOME"]=str(home/n.lower())
        repo=root/"repo"
        run(GIT,"clone","-q","--no-local",origin,repo,env=env)
        git(repo,"checkout","--detach","-q",revs[0],env=env)
        for i,r in enumerate(revs):git(repo,"branch",f"bench-ref-{i}",r,env=env)
        if not native:
            run(args.direct if direct else args.warm,"install",env=env)
            binary=home/".local/bin/anton-worktrees"
            shim=root/"state/bin/git"
            env["PATH"]=str(shim.parent)+":"+env["PATH"]
            run(binary,"register",repo,env=env)
        (home/".zprofile").write_text("export PATH='"+env["PATH"]+"'\n")
        setup=image.sample()
        probe=Probe();probe.control(root)
        def caches():
            if native:
                return sorted(p.parent/"files" for p in (profile/"caches/worktree-checkouts").glob("*/*/directories")
                              if (p.parent/"index").is_file())
            return sorted((root/"state/seeds").glob("*/rust-v1/*/*/tree"))
        def trace():
            path=area/"hits"
            return path.read_text().splitlines() if path.exists() else []
        rows=[]; trees=[]; warms=[]
        with (rpc_client(args,repo,profile,env,area,native) if rpc_mode else contextlib.nullcontext()) as rpc:
            os.sync()
            start=probe.counters(root)
            for i,rev in enumerate(revs):
                for j in range(3):
                    before=trace()
                    require(native or len(caches())==i+int(j>0),"unexpected seed count before creation")
                    if j==0:
                        os.sync()
                        io_start=probe.counters(root)
                    if rpc_mode:
                        name=f"trial-{i}-{j}"
                        response,ms=elapsed(lambda:rpc("vcs.createWorktree",dict(cwd=str(repo),refName=f"bench-ref-{i}",newRefName=name,path=None)))
                        wt=Path(response[2]["worktree"]["path"])
                    else:
                        wt=root/f"tree-{i}-{j}"
                        _,ms=elapsed(lambda:run(shim,"-C",repo,"worktree","add","--detach",wt,rev,env=env))
                    require(wt.resolve().is_relative_to(root) and wt not in trees,"unexpected worktree")
                    status,ss=elapsed(lambda:git(wt,"status","--porcelain=v1","--untracked-files=all",env=env))
                    require(status==b"","dirty checkout")
                    addition=trace()[len(before):]
                    if not native:
                        expect=["seed-hit"] if j else (["adjacent-hit"] if i and direct else [])
                        require(addition==expect,f"{arm} {i}/{j} actual={addition} expected={expect}")
                    require(git(wt,"rev-parse","HEAD",env=env).decode().strip()==rev,"wrong commit")
                    row=dict(revision=i,repeat=j,create_ms=ms,first_status_ms=ss,combined_ms=ms+ss,hits=addition)
                    if j==0:
                        os.sync()
                        row["first_io"]=probe.delta(io_start,probe.counters(root))
                        if not native:
                            output,warm_ms=elapsed(lambda:run(binary,"warm",env=env))
                            require(b'"requested_warm":true' in output and len(caches())==i+1,"automatic warm failure")
                            warms.append(warm_ms)
                        elif i==0:
                            until=time.monotonic()+30
                            while not caches() and time.monotonic()<until: time.sleep(.02)
                            require(len(caches())==1,"native cache failed to publish")
                    trees.append(wt);rows.append(row)
            os.sync()
            flows=probe.delta(start,probe.counters(root))
        created=image.sample()
        sources=caches()
        stable=[stable_streams(s) for s in sources]
        for r,wt in zip(rows,trees):
            shared=sum(any(val==grp[k] for grp in stable) for k,val in enumerate(stable_streams(wt)))
            r["shared_stable"]=shared
            expect=0 if r["repeat"]==0 and (r["revision"]==0 or not (direct or native)) else 32
            require(shared==expect,f"stable mismatch {shared} != {expect}")
        page_offsets=[]
        for i in range(1,4):
            newer=trees[i*3]
            prior=trees[(i-1)*3+1]
            same=total=0
            for n in ["package-lock.json","texture.ppm"]:
                a,b=mapping(newer/n),mapping(prior/n)
                same+=sum(x==y for x,y in zip(a,b)); total+=len(a)
            page_offsets.append([same,total])
        groups=probe.unique_payload([repo,*sources,*trees])
        checks=verify(root,area/"oracle",origin,revs,trees,env)
        final=image.sample()
        return dict(arm=arm,rows=rows,warms_ms=warms,source_and_install_bytes=setup-empty,
                    created_bytes=created-empty,edited_bytes=final-empty,flow_io=flows,first_shared_4k_offsets=page_offsets,
                    changed_file_union_bytes=groups,correct_worktrees=len(checks),seeds=len(sources),
                    io_control=probe.control_data,forced_remounts=getattr(image,"force_count",0))
    finally:
        image.detach()

def main():
    p=argparse.ArgumentParser()
    for k in ["scratch","t3","node","warm","direct","output"]: p.add_argument("--"+k,type=Path,required=True)
    p.add_argument("arms",nargs="+")
    a=p.parse_args()
    os.umask(0o022)
    require(sha(a.warm)!=sha(a.direct),"same binary")
    out=dict(macos=platform.platform(),host=platform.node(),git=run(GIT,"--version").decode().strip(),
             warm_sha256=sha(a.warm),direct_sha256=sha(a.direct),t3_sha256=sha(a.t3),trials=[])
    with tempfile.TemporaryDirectory(dir=a.scratch) as temp:
        tmp=Path(temp);home=tmp/"origin-home";home.mkdir()
        origin=tmp/"origin"; revs=fixture(origin,clean_env(home),change)
        out["revs"]=revs
        for i,arm in enumerate(a.arms):
            print("starting",arm,flush=True)
            out["trials"].append(trial(a,tmp/f"trial-{i}",origin,revs,arm))
            a.output.write_text(json.dumps(out,indent=2)+"\n")
            print("passed",arm,flush=True)
if __name__=="__main__": main()
