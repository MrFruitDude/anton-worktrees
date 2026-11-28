#!/usr/bin/env python3
"""Measure Linux Btrfs worktree allocation before/after Strata maintenance and range sharing.

Example:
  python3 bench/btrfs-ranges/run.py --repository https://github.com/pingdotgg/t3code.git \
    --revision c48413adf9ccba9aace252012155bdc8e99b9e5a --worker ./target/release/strata-worktrees \
    --scratch /path/on/btrfs --output results.json --keep-fixture

Only public Git data is used. The Rust helper is compiled into scratch unless
--partial-binary is supplied. This is a qualification runner, not a daemon.
"""
from __future__ import annotations
import argparse, hashlib, json, os, platform, resource, shutil, subprocess, sys
from pathlib import Path
import tempfile, time

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
from bench import t3_source_corpus as corpus

RANGE_SOURCE = Path(__file__).with_name("partial_dedupe.rs")
MAX_FIXTURE = 4 * 1024**3

def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def state_snapshot(state: Path) -> dict:
    files = []
    logical = allocated = 0
    for p in sorted(state.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        st = p.stat(); logical += st.st_size; allocated += st.st_blocks * 512
        if p.suffix in {".sqlite3", ".db"}:
            files.append({"kind": "worker_database", "name": p.name,
                          "logical_bytes": st.st_size,
                          "allocated_bytes_st_blocks": st.st_blocks * 512})
    return {"logical_bytes": logical, "allocated_bytes_st_blocks": allocated,
            "database_files": files}

def compile_range_source(source: Path, scratch: Path) -> Path:
    dest = scratch / "partial-dedupe"
    result = subprocess.run(["rustc", "-O", str(source), "-o", str(dest)],
                            text=True, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"rustc failed: {result.stderr[-3000:]}")
    return dest

def parse_reports(stdout: str) -> list[dict]:
    reports=[]
    for line in stdout.splitlines():
        try: value=json.loads(line)
        except json.JSONDecodeError: continue
        if isinstance(value,dict) and "files_checked" in value: reports.append(value)
    return reports

def allocation(repo: Path, base: Path, env: dict) -> dict:
    counters={"inline_extents_skipped":0,"unsupported_extents_skipped":0}
    tracked, tracked_detail=corpus.tracked_extent_allocation(repo,env)
    whole=corpus.tree_allocation(base,counters)
    cap=corpus.ensure_cap(base)
    return {"tracked_payload_unique_physical_bytes":tracked,
            "tracked_detail":tracked_detail,
            "whole_fixture_unique_physical_bytes":whole,
            "whole_detail":counters,"fixture_st_blocks_cap_estimate":cap}

def candidates(manifests: list[dict], trees: list[Path]) -> list[tuple[str,int,list[int]]]:
    groups={}
    for wi,m in enumerate(manifests):
        for name,e in m["entries"].items():
            if e.get("kind")=="file" and e.get("bytes",0)>=4096:
                groups.setdefault(name,[]).append((wi,e["index_oid"],int(e["bytes"])))
    selected=[]
    for name,items in groups.items():
        if len({oid for _,oid,_ in items}) < 2: continue
        donor=max(items,key=lambda x:sum(min(x[2],y[2]) for y in items if y[1]!=x[1]))
        targets=[x[0] for x in items if x[1]!=donor[1] and x[0]!=donor[0]]
        if targets: selected.append((name,donor[0],targets))
    return selected

def run(args: argparse.Namespace) -> dict:
    scratch=args.scratch.resolve(strict=True)
    fs=subprocess.run(["findmnt","-n","-o","FSTYPE","-T",str(scratch)],
                      text=True,capture_output=True,check=True).stdout.strip()
    if fs!="btrfs": raise RuntimeError(f"scratch filesystem must be Btrfs, found {fs}")
    worker=args.worker.resolve(strict=True)
    repo_source=args.repository
    env={**os.environ,"HOME":str(scratch),"GIT_CONFIG_NOSYSTEM":"1",
         "GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0",
         "GIT_LFS_SKIP_SMUDGE":"1","LC_ALL":"C",
         "GIT_AUTHOR_NAME":"Strata public corpus","GIT_AUTHOR_EMAIL":"fixture@example.invalid",
         "GIT_COMMITTER_NAME":"Strata public corpus","GIT_COMMITTER_EMAIL":"fixture@example.invalid"}
    base=Path(tempfile.mkdtemp(prefix="strata-btrfs-ranges-",dir=scratch)).resolve()
    subprocess.run(["chattr","+m",str(base)],check=True)
    out={"schema":"strata.btrfs-ranges.v1",
         "source":{"repository":"public Git source","revision":args.revision,
                   "first_parent_sampled_revisions":[],"sparse_profile":list(corpus.SPARSE),
                   "checkout_count_including_base":args.worktrees+1},
         "host":{"platform":platform.platform(),"architecture":platform.machine(),
                 "kernel":platform.release(),"filesystem":fs,
                 "mount_options":subprocess.run(["findmnt","-n","-o","OPTIONS","-T",str(scratch)],text=True,capture_output=True,check=True).stdout.strip(),
                 "git_version":subprocess.run(["git","--version"],text=True,capture_output=True,check=True).stdout.strip(),
                 "compression_disabled_before_population":True},
         "builds":{"worker_sha256":sha_file(worker),"range_source_sha256":sha_file(RANGE_SOURCE)},
         "limits":{"fixture_cap_bytes":MAX_FIXTURE,"max_maintenance_passes":args.max_passes,
                   "max_maintenance_wall_seconds":args.max_seconds,
                   "partial_mode":"32 differing leaves with no accepted bytes for a target causes optional early bailout"},
         "counter_scope":{"tracked":"FIEMAP unique physical data extents across tracked files in all checkouts; inline and filesystem metadata excluded",
                          "whole_fixture":"FIEMAP unique data extents for all regular fixture files, including Git metadata and worker state; excludes filesystem metadata",
                          "shared_repository":"local --shared catalog footprint is included separately when used",
                          "device_io":"per-job physical byte counters may be unavailable; no host-wide device counter is substituted"},
         "setup":{},"allocation":{},"maintenance":{},"partial_ranges":{},"integrity":{},
         "limitations":["Sparse public source profile, not a full project checkout.",
                         "Partial-range scanning is opportunistic; early bailout can miss savings after a long unmatched prefix.",
                         "FIEMAP physical bytes exclude inline data and filesystem metadata."]}
    try:
        clone_args=["git","clone","--no-tags","--no-checkout"]
        is_local=Path(repo_source).exists()
        if is_local: clone_args.append("--shared")
        else: clone_args.extend(["--filter=blob:none"])
        clone_args.extend([repo_source,str(base/"source")])
        t=time.perf_counter(); corpus.run(clone_args,env=env,timeout=600); clone_wall=time.perf_counter()-t
        repo=base/"source"
        git=lambda root,*items: corpus.git(Path(root),*items,env=env,timeout=600)
        if git(repo,"rev-parse",args.revision).strip()!=args.revision:
            git(repo,"fetch","--no-tags","origin",args.revision)
        if git(repo,"rev-parse",args.revision).strip()!=args.revision:
            raise RuntimeError("requested revision was not resolved exactly")
        if git(repo,"rev-parse","--is-shallow-repository").strip()!="false":
            raise RuntimeError("shallow history is not accepted for the sampled history")
        git(repo,"update-ref","refs/heads/strata-corpus-pinned",args.revision)
        git(repo,"symbolic-ref","HEAD","refs/heads/strata-corpus-pinned")
        git(repo,"config","extensions.worktreeConfig","true")
        corpus.sparse_config(repo,env); git(repo,"checkout","--detach",args.revision)
        revisions=corpus.revision_sample(repo,env,args.worktrees)
        add=[]
        for i,commit in enumerate(revisions):
            target=corpus.worktree_path(base,i); c0=resource.getrusage(resource.RUSAGE_CHILDREN); t=time.perf_counter()
            git(repo,"worktree","add","--detach","--no-checkout",target,commit)
            corpus.sparse_config(target,env); git(target,"checkout","--detach",commit)
            c1=resource.getrusage(resource.RUSAGE_CHILDREN)
            add.append({"revision":commit,"wall_seconds":time.perf_counter()-t,
                        "child_user_cpu_seconds":c1.ru_utime-c0.ru_utime,
                        "child_system_cpu_seconds":c1.ru_stime-c0.ru_stime})
            corpus.ensure_cap(base)
        trees=[repo,*[corpus.worktree_path(base,i) for i in range(args.worktrees)]]
        before=[]
        for tree in trees:
            if git(tree,"status","--porcelain").strip(): raise RuntimeError("stock worktree starts dirty")
            before.append(corpus.manifest(tree,env))
        out["source"]["first_parent_sampled_revisions"]=revisions
        out["source"]["object_format"]=before[0]["object_format"]
        out["setup"]={"clone_wall_seconds":clone_wall,"worktree_adds":add,
                      "native_git_setup_wall_seconds":clone_wall+sum(x["wall_seconds"] for x in add),
                      "worktree_count":len(trees)}
        out["integrity"]["index_manifest_sha256_before"]=[m["index_manifest_sha256"] for m in before]
        out["allocation"]["stock"]=allocation(repo,base,env)
        state=base/"state"; state.mkdir(mode=0o700); envw={**env,"STRATA_HOME":str(state)}
        t=time.perf_counter(); c0=resource.getrusage(resource.RUSAGE_CHILDREN)
        corpus.run([worker,"watch",base],env=envw); watch_wall=time.perf_counter()-t
        c1=resource.getrusage(resource.RUSAGE_CHILDREN); passes=[]; started=time.perf_counter(); complete=False
        for i in range(args.max_passes):
            if time.perf_counter()-started>=args.max_seconds: break
            t=time.perf_counter(); c0=resource.getrusage(resource.RUSAGE_CHILDREN)
            process=corpus.run([worker,"maintain"],env=envw,timeout=180)
            c1=resource.getrusage(resource.RUSAGE_CHILDREN); reports=parse_reports(process.stdout)
            passes.append({"pass":i+1,"wall_seconds":time.perf_counter()-t,
                           "child_user_cpu_seconds":c1.ru_utime-c0.ru_utime,
                           "child_system_cpu_seconds":c1.ru_stime-c0.ru_stime,
                           "reports":reports})
            if reports and all(not r.get("limited",False) for r in reports):
                complete=True; break
        if not complete: raise RuntimeError("maintenance queue did not complete within configured budget")
        out["maintenance"]={"watch_wall_seconds":watch_wall,"passes":passes,"complete":True,
                            "cumulative_wall_seconds":sum(p["wall_seconds"] for p in passes),
                            "cumulative_child_user_cpu_seconds":sum(p["child_user_cpu_seconds"] for p in passes),
                            "cumulative_child_system_cpu_seconds":sum(p["child_system_cpu_seconds"] for p in passes),
                            "state_after_worker":state_snapshot(state)}
        worker_manifests=[]
        for tree in trees:
            if git(tree,"status","--porcelain").strip(): raise RuntimeError("worker dirtied a worktree")
            worker_manifests.append(corpus.manifest(tree,env))
        out["integrity"]["index_manifest_sha256_after_worker"]=[m["index_manifest_sha256"] for m in worker_manifests]
        out["allocation"]["worker"]=allocation(repo,base,env)
        source=Path(args.partial_source or RANGE_SOURCE).resolve(strict=True)
        partial=Path(args.partial_binary).resolve(strict=True) if args.partial_binary else compile_range_source(source,scratch)
        out["builds"]["range_binary_sha256"]=sha_file(partial)
        selected=candidates(worker_manifests,trees)
        partial_rows=[]; b=resource.getrusage(resource.RUSAGE_CHILDREN); started=time.perf_counter()
        for relative,donor_index,target_indices in selected:
            donor=trees[donor_index]/relative; targets=[trees[i]/relative for i in target_indices]
            p=subprocess.run(["nice","-n","15","ionice","-c","3",str(partial),"bailout","4096",str(donor),*map(str,targets)],env=envw,text=True,capture_output=True,timeout=300)
            if p.returncode: raise RuntimeError(f"partial range command failed: {p.stderr[-1000:]}")
            row=json.loads(p.stdout); row.update({"relative_path":relative,"donor_worktree":donor_index,"target_worktrees":target_indices})
            partial_rows.append(row)
        c1=resource.getrusage(resource.RUSAGE_CHILDREN)
        out["partial_ranges"]={"candidate_path_groups":len(selected),"rows":partial_rows,
                               "wall_seconds":time.perf_counter()-started,
                               "child_user_cpu_seconds":c1.ru_utime-b.ru_utime,
                               "child_system_cpu_seconds":c1.ru_stime-b.ru_stime,
                               "child_input_block_operations":c1.ru_inblock-b.ru_inblock,
                               "child_output_block_operations":c1.ru_oublock-b.ru_oublock,
                               "ioctl_calls":sum(r["ioctl_calls"] for r in partial_rows),
                               "bytes_submitted_call_sum":sum(r["bytes_submitted"] for r in partial_rows),
                               "bytes_accepted_call_sum_not_net_storage":sum(r["bytes_accepted"] for r in partial_rows),
                               "early_bailed_targets":sum(r["early_bailed_targets"] for r in partial_rows),
                               "state_after_partial":state_snapshot(state)}
        after=[]
        for tree in trees:
            if git(tree,"status","--porcelain").strip(): raise RuntimeError("partial worker dirtied a worktree")
            after.append(corpus.manifest(tree,env,verify_contents=True))
        intact=all(a["index_manifest_sha256"]==b["index_manifest_sha256"] and b["content_mismatches"]==0 for a,b in zip(before,after))
        if not intact: raise RuntimeError("tracked bytes, modes, links or index entries changed")
        out["integrity"].update({"index_manifest_sha256_after_partial":[m["index_manifest_sha256"] for m in after],
                                "content_mismatches":[m["content_mismatches"] for m in after],
                                "all_worktrees_clean":True,"all_hashes_and_modes_preserved":True,
                                "worktree_count":git(repo,"worktree","list","--porcelain").count("worktree "),
                                "independent_edit_probe":corpus.verify_edit_isolation(repo,env,base,after)})
        out["allocation"]["partial"]=allocation(repo,base,env)
        stock=out["allocation"]["stock"]; partial_alloc=out["allocation"]["partial"]
        partial_alloc["tracked_reduction_ratio_vs_stock"]=stock["tracked_payload_unique_physical_bytes"]/partial_alloc["tracked_payload_unique_physical_bytes"]
        partial_alloc["tracked_incremental_bytes_vs_worker"]=out["allocation"]["worker"]["tracked_payload_unique_physical_bytes"]-partial_alloc["tracked_payload_unique_physical_bytes"]
        catalog_bytes=0
        if is_local and os.stat(repo_source).st_dev==os.stat(scratch).st_dev:
            catalog_bytes=corpus.tree_allocation(Path(repo_source),{"inline_extents_skipped":0,"unsupported_extents_skipped":0})
        out["shared_catalog_unique_physical_bytes"]=catalog_bytes
        for key in ("stock","worker","partial"):
            item=out["allocation"][key]
            item["fixture_plus_shared_catalog_bytes"]=item["whole_fixture_unique_physical_bytes"]+catalog_bytes
        out["allocation"]["worker"]["combined_ratio_vs_stock"]=out["allocation"]["stock"]["fixture_plus_shared_catalog_bytes"]/out["allocation"]["worker"]["fixture_plus_shared_catalog_bytes"]
        out["allocation"]["partial"]["combined_ratio_vs_stock"]=out["allocation"]["stock"]["fixture_plus_shared_catalog_bytes"]/out["allocation"]["partial"]["fixture_plus_shared_catalog_bytes"]
        out["complete"]=True
    finally:
        out["fixture_path"]="$FIXTURE" if args.keep_fixture else None
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(out,indent=2,sort_keys=True)+"\n")
        if not args.keep_fixture: shutil.rmtree(base,ignore_errors=True)
    print(json.dumps({"complete":out.get("complete"),"output":str(args.output),
                      "allocation":out.get("allocation",{}).get("partial",{})},sort_keys=True))
    return out

def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository",required=True,help="public Git remote or local bare mirror")
    parser.add_argument("--revision",required=True,help="full immutable commit ID")
    parser.add_argument("--worker",type=Path,required=True,help="Strata worker binary under test")
    parser.add_argument("--scratch",type=Path,required=True,help="existing Btrfs directory")
    parser.add_argument("--output",type=Path,required=True,help="JSON result path")
    parser.add_argument("--partial-source",type=Path,help="Rust FIDEDUPERANGE helper source")
    parser.add_argument("--partial-binary",type=Path,help="prebuilt helper, if available")
    parser.add_argument("--worktrees",type=int,default=12)
    parser.add_argument("--max-passes",type=int,default=256)
    parser.add_argument("--max-seconds",type=int,default=1200)
    parser.add_argument("--keep-fixture",action="store_true")
    args=parser.parse_args()
    if not 1<=args.worktrees<=12: parser.error("--worktrees must be 1..12")
    run(args)
    return 0
if __name__=="__main__": raise SystemExit(main())
