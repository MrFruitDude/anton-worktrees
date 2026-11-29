"""Compare native reflink histories and Anton forks on the same Btrfs filesystem."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import resource
import select
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
LAB = runpy.run_path(str(HERE.parent / "verify.py"))
FORK = runpy.run_path(str(HERE.parent / "fork" / "verify.py"))
run, digest, attrs, record = (LAB[name] for name in ("run", "digest", "attrs", "record"))
COUNT = LAB["COUNT"]


def phase_data(root):
    source = root/"source"
    state = json.loads((source/"fixture.json").read_text())
    rel, orig, edits = (state[key] for key in ("relative", "attrs", "edits"))
    for row in [*orig, *(edit["new"] for edit in edits)]:
        row.update(uid=os.geteuid(), gid=os.getegid())
    dirs = [{name: attrs(source/"base"/f"tree-{i:02}"/name)
             for name in ("target", "target/release", "target/release/deps")}
            for i in range(COUNT)]
    return rel, orig, edits, dirs


def native_trees(native, version):
    parent = native/("worktrees" if version == "latest" else version)
    return [parent/f"tree-{i:02}" for i in range(COUNT)]


def check_native(trees, rel, dirs, expected):
    for tree, target_dirs, spec in zip(trees, dirs, expected, strict=True):
        assert record(tree/rel) == spec
        assert all(attrs(tree/name) == value for name, value in target_dirs.items())


def clone_files(trees, donor_trees, rel, dirs):
    for dst, src, mode in zip(trees, donor_trees, dirs, strict=True):
        (dst/rel).parent.mkdir(parents=True, exist_ok=True)
        run("cp", "--reflink=always", "--preserve=mode,timestamps", src/rel, dst/rel)
        assert not (dst/rel).samefile(src/rel)
        LAB["make_dirs"](dst, mode)


def create_native(args, root, rel, original, edits, dirs, first, latest):
    native = root/"native"
    current = LAB["setup_workspace"](native/"worktrees")
    one = current[0]/rel
    one.parent.mkdir(parents=True, exist_ok=True)
    run("cp", "--reflink=never", "--preserve=mode,timestamps", root/"source/base/tree-00"/rel, one)
    for index, tree in enumerate(current):
        if index:
            (tree/rel).parent.mkdir(parents=True, exist_ok=True)
            run("cp","--reflink=always", one, tree/rel)
        expected = original[index]
        (tree/rel).chmod(expected["mode"])
        os.utime(tree/rel, ns=(expected["mtime_ns"],)*2)
        LAB["make_dirs"](tree, dirs[index])
    check_native(current, rel, dirs, original)
    first_history = native_trees(native, "rollback-0")
    second_history = native_trees(native, "rollback-1")
    LAB["changed"](current[0]/rel, edits[0])
    clone_files(first_history, current, rel, dirs)
    LAB["changed"](current[1]/rel, edits[1])
    clone_files(second_history, current, rel, dirs)
    for paths, version in ((first_history, first), (second_history, latest), (current, latest)):
        check_native(paths, rel, dirs, version)
    inodes = {(path/rel).stat().st_ino for path in [*current, *first_history, *second_history]}
    assert len(inodes) == COUNT * 3
    return LAB["compile_app"](args, root/"runtime", current[0], rel)


def paths(root):
    anton = root/"anton"
    return (anton, anton/"generation-1", anton/"generation-2", anton/"rollback-0",
            anton/"rollback-1", anton/"original-layers")


def receipt(path):
    return json.loads((path/"reopen.json").read_text())


def phase_build(args, root):
    rel, orig, edits, dirs = phase_data(root)
    first = [edits[0]["new"], *orig[1:]]
    latest = [edits[0]["new"], edits[1]["new"], *orig[2:]]
    native = create_native(args, root, rel, orig, edits, dirs, first, latest)
    anton, g1, g2, r0, r1, original = paths(root)
    trees = LAB["setup_workspace"](anton/"worktrees")
    runtime = root/"runtime"
    (anton/"profiles").mkdir()
    original.mkdir(mode=0o700)
    for name in ("base.anton","base-meta","seed.side"):
        run("cp","--reflink=never","--preserve=mode,timestamps",root/"source"/name,anton/name)
    app = {}

    def view(label, gen=None):
        return LAB["mount"](args, runtime, anton, label, gen)

    def overlay(lower, layers):
        return LAB["QUAL"]["overlays"](trees, lower, Path(layers))

    with view("seed") as (lower, _):
        with overlay(lower, original):
            LAB["verify_tree_state"](trees, lower, rel, dirs, orig, orig)
            LAB["changed"](trees[0]/rel, edits[0])
    first_close = LAB["receipt"](args, ["close", anton/"base.anton", anton/"seed.side", original,
                                      g1, "--base-metadata", anton/"base-meta"], g1, "checkpointed")
    Path(first_close["checkpoint"]).chmod(0o400)
    fork0 = FORK["fork"](args, g1, r0, "hardlink")
    with view("first", g1) as (lower, _):
        with overlay(lower, first_close["layers"]):
            LAB["verify_tree_state"](trees, lower, rel, dirs, first, first)
            LAB["changed"](trees[1]/rel, edits[1])
    second_close = LAB["receipt"](args, ["close-next", g1, g2], g2, "checkpointed")
    fork1 = FORK["fork"](args, g2, r1, "copy")
    for label, generation, saved, state in (
        ("rollback-0", r0, fork0, first), ("rollback-1", r1, fork1, latest),
        ("latest", g2, second_close, latest),
    ):
        with view(label, generation) as (lower, _):
            with overlay(lower, saved["layers"]):
                app[label] = LAB["prepare_profile"](args, anton, runtime, trees[-1], lower, rel, label)
                LAB["verify_tree_state"](trees, lower, rel, dirs, state, state)
    assert len({value["executable_sha256"] for value in [native,*app.values()]}) == 1
    return dict(native=native, anton=app, distinct_native_file_inodes=3*COUNT,
                actual_native_reflinks=2*COUNT+COUNT-1,
                fork_storage=[fork0["capture"]["checkpoint_storage"], fork1["capture"]["checkpoint_storage"]])


def phase_retire(args, root):
    rel, orig, edits, dirs = phase_data(root)
    first, latest = [edits[0]["new"], *orig[1:]], [edits[0]["new"], edits[1]["new"], *orig[2:]]
    anton,g1,g2,r0,r1,original = paths(root)
    expected = ((r0,first),(r1,latest),(g2,latest))
    targets = [anton/"worktrees"/f"tree-{i:02}" for i in range(COUNT)]
    for target in (original, g1, anton/"seed.side"):
        LAB["scoped_remove"](root, target)
    for index,(generation,state) in enumerate(expected):
        with LAB["mount"](args, root/"runtime", anton, f"retired-{index}", generation) as (lower,_):
            with LAB["QUAL"]["overlays"](targets,lower,Path(receipt(generation)["layers"])):
                LAB["verify_tree_state"](targets, lower, rel, dirs, state, state)
    return dict(verified_views=len(expected), files_each=COUNT, directories_each=COUNT*3)


def rollback_edit(root, rel, latest):
    control = (root/"source/base/tree-01"/rel).read_bytes()
    stamp = "1700000223"
    want = hashlib.sha256(control[:16]+stamp.encode().ljust(12)+control[28:]).hexdigest()
    private = latest[1] | dict(sha256=want, mode=0o644, mtime_ns=LAB["APP"]["STAMP"]+399999)
    expected = [latest[0], private, *latest[2:]]
    return expected, dict(timestamp=stamp, new=private)


def phase_write(args, root):
    rel, orig, edits, dirs = phase_data(root)
    first, latest = [edits[0]["new"], *orig[1:]], [edits[0]["new"], edits[1]["new"], *orig[2:]]
    anton, _,g2,r0,r1,_ = paths(root)
    expected, change = rollback_edit(root, rel, latest)
    nt = {tag:native_trees(root/"native",tag) for tag in ("latest","rollback-0","rollback-1")}
    LAB["changed"](nt["rollback-1"][1]/rel, change)
    check_native(nt["latest"], rel, dirs, latest)
    check_native(nt["rollback-0"], rel, dirs, first)
    check_native(nt["rollback-1"], rel, dirs, expected)
    scratch = root/"runtime"
    compiled_native = LAB["compile_app"](args, scratch, nt["rollback-1"][1], rel)
    latest_trees = [anton/"worktrees"/f"tree-{i:02}" for i in range(COUNT)]
    rollback_trees = LAB["setup_workspace"](scratch/"separate-worktrees")
    latest_layers, rollback_layers = (Path(receipt(path)["layers"]) for path in (g2,r1))
    with LAB["mount"](args,scratch,anton,"live-latest",g2) as (current,_):
        with LAB["mount"](args,scratch,anton,"live-rollback",r1) as (branch,_):
            with LAB["QUAL"]["overlays"](latest_trees,current,latest_layers):
                with LAB["QUAL"]["overlays"](rollback_trees,branch,rollback_layers):
                    LAB["changed"](rollback_trees[1]/rel, change)
                    LAB["verify_tree_state"](latest_trees,current,rel,dirs,latest,latest)
                    LAB["verify_tree_state"](rollback_trees,branch,rel,dirs,expected,latest)
                    compiled_anton = LAB["compile_app"](args, scratch, rollback_trees[1], rel)
    with LAB["mount"](args,scratch,anton,"post-write-reopen",r1) as (branch,_):
        with LAB["QUAL"]["overlays"](rollback_trees,branch,rollback_layers):
            LAB["verify_tree_state"](rollback_trees,branch,rel,dirs,expected,latest)
    with LAB["mount"](args,scratch,anton,"other-rollback",r0) as (branch,_):
        with LAB["QUAL"]["overlays"](rollback_trees,branch,Path(receipt(r0)["layers"])):
            LAB["verify_tree_state"](rollback_trees,branch,rel,dirs,first,first)
    assert compiled_native["executable_sha256"] == compiled_anton["executable_sha256"]
    return dict(native=compiled_native, anton=compiled_anton, native_isolated=True, anton_isolated=True,
                independent_rollback_reopened=True, latest_and_siblings_unchanged=True)


def measured_close(args, previous, successor):
    with tempfile.TemporaryFile() as output:
        usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        started = time.monotonic_ns()
        with subprocess.Popen([args.candidate, "close-next", previous, successor], stdout=output) as child:
            with os.fdopen(os.pidfd_open(child.pid), "rb") as complete:
                if not select.select([complete], [], [], 40)[0]:
                    child.kill()
                    raise RuntimeError("close-next timed out")
            # pidfd becomes readable at exit. Before waiting, the exited process still owns its IO counters.
            elapsed = time.monotonic_ns() - started
            stats = {}
            for row in Path(f"/proc/{child.pid}/io").read_text().splitlines():
                key, value = row.split(":", 1)
                stats[key] = int(value)
            assert child.wait() == 0
        usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        output.seek(0)
        returned = json.load(output)
    saved = (successor/"reopen.json").read_bytes()
    assert json.loads(saved) == returned and returned["outcome"] == "checkpointed"
    assert hashlib.sha256(saved).digest() == (successor/"reopen.sha256").read_bytes()
    return dict(wall_ms=elapsed/1e6, user_ms=(usage_after.ru_utime-usage_before.ru_utime)*1000,
                system_ms=(usage_after.ru_stime-usage_before.ru_stime)*1000, process_io=stats,
                checkpoint_bytes=Path(returned["checkpoint"]).stat().st_size,
                superseded_checkpoint_bytes=Path(receipt(previous)["checkpoint"]).stat().st_size)


def settle_edit(args, root, retire):
    rel, orig, edits, dirs = phase_data(root)
    first, latest = [edits[0]["new"], *orig[1:]], [edits[0]["new"], edits[1]["new"], *orig[2:]]
    anton, _, g2, r0, r1, _ = paths(root)
    successor = anton/"edited-rollback-1"
    expected, _ = rollback_edit(root, rel, latest)
    if retire:
        staged, previous = receipt(successor), receipt(r1)
        assert not Path(staged["layers"]).resolve().is_relative_to(r1)
        assert not Path(staged["checkpoint"]).resolve().is_relative_to(r1)
        assert Path(previous["layers"]).resolve().is_relative_to(r1)
        assert Path(previous["checkpoint"]).resolve().is_relative_to(r1)
        LAB["scoped_remove"](root, r1)
        stats = dict(superseded_generation_removed=True)
    else:
        stats = measured_close(args, r1, successor)
    stage = "retire-edited" if retire else "settled"
    scratch = root/"runtime"
    trees = [anton/"worktrees"/f"tree-{i:02}" for i in range(COUNT)]
    for index, (generation, state) in enumerate(((successor, expected), (r0, first), (g2, latest))):
        with LAB["mount"](args, scratch, anton, f"{stage}-{index}", generation) as (lower, _):
            with LAB["QUAL"]["overlays"](trees, lower, Path(receipt(generation)["layers"])):
                LAB["verify_tree_state"](trees, lower, rel, dirs, state, state)
                if generation == successor:
                    stats["compiler"] = LAB["compile_app"](args, scratch, trees[1], rel)
    return stats | dict(verified_views=3, files_each=COUNT, directories_each=COUNT*3)


def profiles(root):
    active = {}
    for line in run("btrfs","filesystem","df","--raw",root).splitlines():
        design = line.split(":",1)[0].split(", ")
        if design[0] in ("Data","Metadata","System"):
            assert design[0] not in active
            active[design[0]] = design[1]
    assert active == dict(Data="single",Metadata="DUP",System="DUP"), active
    return active


def physical(root, args):
    # Flush the private file writes before querying the on-disk allocation.
    run("btrfs","filesystem","sync",root)
    result = json.loads(run(
        "docker","run","--rm","--network","none","--read-only","--cap-add","SYS_ADMIN",
        "--mount",f"type=bind,src={root},dst=/inspect,readonly",
        "--mount",f"type=bind,src={args.probe},dst=/measure,readonly",
        "debian:bookworm-slim","/measure","/inspect",
    ))
    result["private_tree_physical_metadata_bytes"] = 2 * result["private_tree_logical_metadata_bytes"]
    result["scoped_physical_bytes"] = result["unique_data_bytes"] + result["private_tree_physical_metadata_bytes"]
    fiemap_run = subprocess.run(
        ["unshare", "-Ur", "--", "btrfs", "filesystem", "du", "--raw", "-s", root],
        check=True, capture_output=True, text=True,
    )
    assert not fiemap_run.stderr, fiemap_run.stderr
    lines = fiemap_run.stdout.splitlines()
    totals = lines[-1].split(maxsplit=3)
    assert len(totals)==4 and all(value.isdecimal() for value in totals[:3]), lines
    fiemap = dict(zip(("total", "exclusive", "set_shared"),map(int,totals[:3]),strict=True))
    pnodes = [path for path in root.rglob("*") if path.is_file() and not path.is_symlink()]
    distinct = {(p.stat().st_dev,p.stat().st_ino):p.stat().st_size for p in pnodes}
    return dict(on_disk=result, fiemap=fiemap, logical_unique_inode_file_bytes=sum(distinct.values()),
                regular_file_paths=len(pnodes), regular_file_inodes=len(distinct))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("writer","packer","candidate","mount","study","rustc","inventory","scratch","probe","output"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--inside", choices=("build","retire","write","settle","retire-edited"), help=argparse.SUPPRESS)
    parser.add_argument("--root", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    for key,value in vars(args).items():
        if isinstance(value,Path):
            setattr(args,key,value.resolve(strict=key!="output"))
    if args.inside:
        assert os.readlink("/proc/self/ns/mnt") != os.environ["ANTON_BTRFS_PARENT"]
        assert os.geteuid() == 0 and os.getegid() == 0
        phases = {"build": phase_build, "retire": phase_retire, "write": phase_write}
        if args.inside in phases:
            result = phases[args.inside](args, args.root)
        else:
            result = settle_edit(args, args.root, args.inside == "retire-edited")
        print(json.dumps(result),flush=True)
        return
    assert not args.output.exists()
    assert run("findmnt","-T",args.scratch,"-n","-o","FSTYPE") == "btrfs"
    options = run("findmnt","-T",args.scratch,"-n","-o","OPTIONS").split(",")
    compression, = (name for name in options if name.startswith("compress="))
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                      GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    env = os.environ | {"ANTON_BTRFS_PARENT":os.readlink("/proc/self/ns/mnt")}
    result = dict(kernel=os.uname().release, compression=compression, profiles=profiles(args.scratch),
                  docker_base_image=run("docker","image","inspect","debian:bookworm-slim","--format","{{.Id}}"),
                  binaries={key:digest(getattr(args,key))
                            for key in ("writer","packer","candidate","mount","study","rustc","probe","inventory")},
                  runner_sha256=digest(Path(__file__)), extent_reader_sha256=digest(HERE/"measure.c"))
    with tempfile.TemporaryDirectory(prefix="cb-",dir=args.scratch) as content:
        root = Path(content)
        stage = root/"source"
        stage.mkdir()
        (root/"runtime").mkdir()
        fixture = {}
        LAB["APP"]["prepare"](args,stage,fixture)
        for name in ("native","anton"):
            run("btrfs","subvolume","create",root/name)
        # Btrfs assigns a different virtual st_dev to each subvolume.
        fs_uuid = [run("findmnt", "-T", root/name, "-n", "-o", "UUID") for name in ("native","anton")]
        assert fs_uuid[0] and fs_uuid[0] == fs_uuid[1]

        def phase(name):
            output = subprocess.check_output(
                ["unshare","-Urnm","--propagation","private","--",sys.executable,"-B",*sys.argv,
                 "--inside",name,"--root",root],env=env,text=True,timeout=150,
            )
            return json.loads(output)

        result["build"] = phase("build")
        result["native_three_views"] = physical(root/"native",args)
        result["anton_coexistence"] = physical(root/"anton",args)
        result["retirement"] = phase("retire")
        result["anton_compact_three_views"] = physical(root/"anton",args)
        result["private_write"] = phase("write")
        assert result["private_write"]["native"]["executable_sha256"] == result["build"]["native"]["executable_sha256"]
        result["native_after_private_write"] = physical(root/"native",args)
        result["anton_after_private_write"] = physical(root/"anton",args)
        result["settle_close"] = phase("settle")
        result["anton_close_coexistence"] = physical(root/"anton",args)
        result["settle_retirement"] = phase("retire-edited")
        result["anton_settled_three_views"] = physical(root/"anton",args)
        for stage in ("settle_close", "settle_retirement"):
            assert result[stage]["compiler"]["executable_sha256"] == result["build"]["native"]["executable_sha256"]
    assert not root.exists()
    result.update(state="complete", fixture=fixture, private_subvolumes_removed=True,
                  same_btrfs_filesystem=True)
    with args.output.open("x") as stream:
        json.dump(result,stream,indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
