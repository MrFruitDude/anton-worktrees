"""Run packaged T3 across two managed checkpoint generations."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
CHUNKS = HERE.parents[1]
QUAL = runpy.run_path(str(HERE.parent / "qualification" / "verify.py"))
T3 = runpy.run_path(str(CHUNKS / "t3-compiler" / "run.py"))
CAPACITY = T3["CAPACITY"]
record = QUAL["record"]
run = QUAL["run"]
attrs = QUAL["attrs"]
digest = QUAL["digest"]
STAMP = 1_736_500_123_654_320_123
FILE_COUNT = 4


def elapsed(start):
    return (time.monotonic_ns()-start)/1e6


def prepare(args, root, report):
    inventory = json.loads(args.inventory.read_text())
    group = inventory["groups"][0]
    relative, = (name for name in group["files"]
                 if name.startswith("target/release/deps/libzerocopy-") and name.endswith(".rlib"))
    known = group["files"][relative]
    source = Path(group["root"]) / relative
    assert digest(source) == known["sha256"]
    groups, all_attrs, trees = [], [], []
    original = source.read_bytes()
    edits = []
    for i in range(FILE_COUNT):
        tree = root / "base" / f"tree-{i:02}"
        target = tree / relative
        target.parent.mkdir(parents=True)
        shutil.copyfile(source, target)
        target.chmod(0o644)
        os.utime(target, ns=(STAMP + i, STAMP + i))
        all_attrs.append(record(target))
        trees.append(tree)
        groups.append(dict(root=str(tree), files={relative:known}))
        if i < 2:
            timestamp = str(1_700_000_001 + i)
            modified = original[:16] + timestamp.encode().ljust(12) + original[28:]
            expected = all_attrs[-1] | dict(sha256=hashlib.sha256(modified).hexdigest(),
                                           mode=(0o640 if i == 0 else 0o600),
                                           mtime_ns=STAMP+17100+i)
            assert expected["sha256"] != known["sha256"]
            edits.append(dict(timestamp=timestamp, new=expected))
        for level, path in enumerate(target.parents):
            if path == tree:
                break
            stamp = STAMP + 32000 + i*10 + level
            os.utime(path, ns=(stamp, stamp))
    control = root / "inventory.json"
    control.write_text(json.dumps(dict(groups=groups)))
    archive, meta, layers, seed = (root/name for name in ("base.anton","base-meta","original-layers","seed.side"))
    run(args.writer, "create-indexed", control, archive)
    if getattr(args, "verity_fast", False):
        # Enable fs-verity only on this test's freshly created, private archive.
        with archive.open("rb") as handle:
            fcntl.ioctl(handle, 0x40806685, struct.pack("=IIII112x", 1, 1, 4096, 0))
        report["sealed_archive"] = True
    base_meta = json.loads(run(args.packer, "capture-base-metadata", archive, meta, *trees))
    assert base_meta["files"] == FILE_COUNT
    layers.mkdir()
    empty = root / "empty.json"
    empty.write_text("[]")
    run(args.packer, "pack-metadata", archive, layers, empty, seed)
    private = dict(relative=relative, attrs=all_attrs, edits=edits,
                   target_dirs=[attrs(tree/"target") for tree in trees])
    (root/"fixture.json").write_text(json.dumps(private))
    report.update(archive_sha256=digest(archive), artifact_bytes=known["bytes"],
                  base_artifact_sha256=known["sha256"], host_metadata_captured=True)


def terminal(args, root, tree, i, relative, expected, change, rpc, env, label):
    source = root / "consumer.rs"
    source.write_text(T3["COMPILER"]["SOURCE"])
    exe = root / "consumer"
    stdout, stderr = root / "consumer.stdout", root / "consumer.stderr"
    assert not exe.exists()
    config = root / "terminal-action.json"
    config.write_text(json.dumps(dict(tree=str(tree), exe=str(exe), stdout=str(stdout),
                                     stderr=str(stderr), library=relative, original=expected, edit=change)))
    compiler = [args.rustc, os.path.relpath(source, tree), "--edition=2021",
                "--extern", f"zerocopy={relative}", "-L", f"dependency={Path(relative).parent}",
                "-o", os.path.relpath(exe, tree)]
    post = shlex.join(map(str, ["/usr/bin/python3", "-B", HERE/"terminal_action.py", config]))
    shell = (f'before=$(date +%s%N); {shlex.join(map(str, compiler))} && after=$(date +%s%N)'
             f' && {shlex.quote(str(exe))} >{shlex.quote(str(stdout))} 2>{shlex.quote(str(stderr))}'
             f' && {post} "$before" "$after"')
    request = rpc | dict(threadId=f"fixture-{i}", cwd=str(tree), buildCommand=shell, builds=1)
    response = subprocess.run(["/usr/bin/node", CHUNKS/"t3-compiler"/"terminal.mjs"],
                              input=json.dumps(request), env=env, capture_output=True,
                              text=True, timeout=75)
    if response.returncode:
        print(response.stderr.replace(str(root), "<trial>"), file=sys.stderr)
        raise RuntimeError("T3 terminal did not finish successfully")
    result = json.loads(response.stdout)
    sample, = result["samples"]
    assert stdout.read_bytes() == b"98\n" and sample["stdout"] == "98\n"
    assert sample["executable_sha256"] == digest(exe)
    assert sample["observed_artifact"] == expected | {"mtime_ns": str(expected["mtime_ns"])}
    if change:
        wanted = change["new"]
        assert sample["written_artifact"] == wanted | {"mtime_ns": str(wanted["mtime_ns"])}
    exe.unlink()
    return dict(label=label, terminal=result)


def verified(trees, lower, relative, expect, directories, heads):
    for i, tree in enumerate(trees):
        assert run("git","-C",tree,"branch","--show-current") == f"bench-{i}"
        assert run("git","-C",tree,"rev-parse","HEAD") == heads[i]
        assert run("git","-C",tree,"status","--porcelain=v1","--untracked-files=all") == ""
        overlay_root = tree/"target"
        assert attrs(overlay_root) == directories[i]
        assert record(tree/relative) == expect[i]
        assert record(lower/f"tree-{i:02}"/relative) == expect[i]
    return dict(sha256_and_file_attrs_verified=len(trees), target_root_attrs_verified=len(trees),
                branches=len(trees), clean_worktrees=len(trees))


def close(args, root, argv, dest):
    began = time.monotonic_ns()
    result = subprocess.run([args.packer, *argv], capture_output=True, text=True, timeout=50)
    wall = elapsed(began)
    if result.returncode:
        raise RuntimeError(result.stderr.strip().replace(str(root), "<trial>"))
    receipt = json.loads((dest/"reopen.json").read_text())
    assert json.loads(result.stdout) == receipt
    assert hashlib.sha256((dest/"reopen.json").read_bytes()).digest() == (dest/"reopen.sha256").read_bytes()
    assert receipt["outcome"] == "checkpointed"
    layers = Path(receipt["layers"])
    assert layers == dest/"layers" and layers.is_dir()
    assert not any(path.is_file() for path in layers.glob("upper-*/**/*"))
    safe = dict(wall_ms=wall, outcome=receipt["outcome"], captured_files=receipt["capture"]["files"],
                checkpoint_bytes=Path(receipt["checkpoint"]).stat().st_size,
                checkpoint_sha256=digest(Path(receipt["checkpoint"])))
    return receipt, safe


@contextmanager
def generation_mount(args, root, generation, label):
    lower, sock = root/"lower", root/f"{label}.sock"
    lower.mkdir(exist_ok=True)
    started = time.monotonic_ns()
    flags = ["--verity-fast"] if getattr(args, "verity_fast", False) else []
    with (root/f"{label}.log").open("wb") as logs:
        child = subprocess.Popen([args.mount,"--generation",generation,lower,sock,"--no-open",*flags],
                                 stdout=logs,stderr=logs)
        try:
            deadline = time.monotonic()+12
            while not os.path.ismount(lower):
                if child.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError((root/f"{label}.log").read_text().replace(str(root),"<trial>"))
                time.sleep(.005)
            yield lower, elapsed(started)
        finally:
            if os.path.ismount(lower):
                run("umount",lower)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
    assert child.returncode == 0 and not os.path.ismount(lower)
    if flags:
        assert "base verification: fs-verity" in (root/f"{label}.log").read_text()


def rejection(argv, dest, text, root):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=15)
    assert result.returncode and text in result.stderr, result.stderr.replace(str(root),"<trial>")
    assert not dest.exists()
    return dict(exit_code=result.returncode, expected_diagnostic=text, output_absent=True)


def foreign_child(packer, generation, output, lower, *tops):
    for path in [*tops, lower]:
        run("umount","--lazy",path)
    assert not any(os.path.ismount(path) for path in [*tops,lower])
    result = rejection([packer,"close-next",generation,output], Path(output),
                       "another session holds the layers directory lock", Path(output).parent)
    print(json.dumps(result | {"cloned_namespace_mounts_detached":True}))


def stale_controls(args, root, latest, receipt):
    layer = Path(receipt["layers"])
    saved = latest/"temporary-original-layers"
    layer.rename(saved)
    layer.mkdir()
    try:
        output = root/"stale-close"
        close_result = rejection([args.packer,"close-next",latest,output],output,
                                 "reopen writable layers changed",root)
        mountpoint, socket = root/"stale-lower", root/"stale.sock"
        mountpoint.mkdir()
        mount_result = rejection([args.mount,"--generation",latest,mountpoint,socket],socket,
                                 "reopen writable layers changed",root)
        assert not os.path.ismount(mountpoint)
    finally:
        layer.rmdir()
        saved.rename(layer)
    return dict(close=close_result,mount=mount_result,original_layer_inode_restored=True)


def exercise(args, root, report, save):
    plan = json.loads((root/"fixture.json").read_text())
    relative, expected, edits, dirs = (plan[key] for key in ("relative","attrs","edits","target_dirs"))
    for item in [*expected,*dirs,*(edit["new"] for edit in edits)]:
        item.update(uid=os.geteuid(),gid=os.getegid())
    archive, meta, layers, seed = (root/name for name in ("base.anton","base-meta","original-layers","seed.side"))
    first, second = root/"generation-1", root/"generation-2"
    report["terminal_commands"] = []
    with T3["profile"](args, root, 0) as (trees, env, rpc, t3_state):
        report["t3"] = t3_state
        heads = [run("git","-C",tree,"rev-parse","HEAD") for tree in trees]
        assert len(set(heads))==1
        with QUAL["lower_mount"](args.mount,archive,seed,meta,root,"seed") as lower:
            with QUAL["overlays"](trees,lower,layers):
                report["initial"] = verified(trees,lower,relative,expected,dirs,heads)
                report["terminal_commands"].append(terminal(
                    args,root,trees[0],0,relative,expected[0],edits[0],rpc,env,"seed compile and edit"))
                assert record(trees[0]/relative)==edits[0]["new"]
                assert record(lower/"tree-00"/relative)==expected[0]
                assert record(trees[1]/relative)==expected[1]
        assert not any(os.path.ismount(t/"target") for t in trees)
        saved_first, report["first_close"] = close(
            args,root,["close",archive,seed,layers,first,"--base-metadata",meta],first)
        assert report["first_close"]["captured_files"]==1
        expected[0] = edits[0]["new"]
        save()
        with generation_mount(args,root,first,"generation-one") as (lower,wall):
            report["generation_one_mount_ms"] = wall
            started = time.monotonic_ns()
            with QUAL["overlays"](trees,lower,Path(saved_first["layers"])):
                report["generation_one_overlay_attach_ms"] = elapsed(started)
                report["generation_one"] = verified(trees,lower,relative,expected,dirs,heads)
                report["terminal_commands"].append(terminal(
                    args,root,trees[0],0,relative,expected[0],None,rpc,env,"first generation compile"))
                report["terminal_commands"].append(terminal(
                    args,root,trees[1],1,relative,expected[1],edits[1],rpc,env,"first generation sibling compile and edit"))
                assert record(trees[1]/relative)==edits[1]["new"]
                assert record(lower/"tree-01"/relative)==expected[1]
                with (trees[1]/relative).open("rb") as handle:
                    native = subprocess.run(["umount",trees[1]/"target"],capture_output=True,text=True,timeout=10)
                    assert native.returncode and "busy" in native.stderr
                    refuse = root/"busy-foreign"
                    foreign = json.loads(run("unshare","--mount","--propagation","private","--",
                        sys.executable,"-B",Path(__file__).resolve(),"--foreign-control",args.packer,
                        first,refuse,lower,*(tree/"target" for tree in trees)))
                    assert not refuse.exists() and all(os.path.ismount(t/"target") for t in trees)
                    assert handle.read(8)==b"!<arch>\n"
                    report["open_descriptor"] = dict(normal_unmount_refused=True, foreign_close=foreign)
        assert not any(os.path.ismount(t/"target") for t in trees)
        saved_second, report["close_next"] = close(args,root,["close-next",first,second],second)
        assert report["close_next"]["captured_files"]==1
        expected[1] = edits[1]["new"]
        save()
        with generation_mount(args,root,second,"generation-two") as (lower,wall):
            report["generation_two_mount_ms"] = wall
            started = time.monotonic_ns()
            with QUAL["overlays"](trees,lower,Path(saved_second["layers"])):
                report["generation_two_overlay_attach_ms"] = elapsed(started)
                report["generation_two"] = verified(trees,lower,relative,expected,dirs,heads)
                report["terminal_commands"].append(terminal(
                    args,root,trees[1],1,relative,expected[1],None,rpc,env,"second generation compile"))
        report["stale_layers"] = stale_controls(args,root,second,saved_second)
        with generation_mount(args,root,second,"generation-restored") as (lower,_):
            with QUAL["overlays"](trees,lower,Path(saved_second["layers"])):
                report["restored_after_stale_control"] = verified(trees,lower,relative,expected,dirs,heads)
    assert len({row["terminal"]["samples"][0]["executable_sha256"] for row in report["terminal_commands"]})==1
    assert not any(os.path.ismount(t/"target") for t in trees)
    if getattr(args, "verity_fast", False):
        report["verified_verity_mounts"] = 3


def main():
    if sys.argv[1:2]==["--foreign-control"]:
        foreign_child(*sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("t3","inventory","writer","packer","mount","rustc","scratch","output"):
        parser.add_argument("--"+key,type=Path,required=True)
    parser.add_argument("--verity-fast",action="store_true",help="Seal the disposable base and require kernel verification on all three reopens")
    parser.add_argument("--private-root",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    for key,value in vars(args).items():
        if isinstance(value,Path):
            setattr(args,key,value.resolve(strict=key!="output"))
    if args.output.exists() and not args.private_root:
        parser.error("choose a new output")
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C",GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
    namespaces=[os.readlink(f"/proc/self/ns/{kind}") for kind in ("user","mnt","net")]
    report=(json.loads(args.output.read_text()) if args.private_root else
            dict(state="running",host=os.uname().machine,kernel=os.uname().release,
                 filesystem=run("findmnt","-T",args.scratch,"-n","-o","FSTYPE"),
                 sha256={key:digest(getattr(args,key)) for key in ("writer","packer","mount","t3","inventory","rustc")},
                 runner_sha256=digest(Path(__file__)),terminal_action_sha256=digest(HERE/"terminal_action.py")))
    def save():
        tmp=args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(report,indent=2)+"\n")
        tmp.replace(args.output)
    if args.private_root:
        previous=os.environ["ANTON_T3_GEN_NS"].split(",")
        assert all(a!=b for a,b in zip(namespaces,previous,strict=True))
        run("ip","link","set","lo","up")
        assert [row.split()[0] for row in run("ip","-br","link").splitlines()]==["lo"]
        report["loopback_only"]=True
        exercise(args,args.private_root,report,save)
        save()
        return
    save()
    try:
        with tempfile.TemporaryDirectory(prefix="tg-",dir=args.scratch) as temporary:
            root=Path(temporary)
            prepare(args,root,report)
            save()
            command=["unshare","-Urnm","--propagation","private","--",
                     sys.executable,"-B",*sys.argv,"--private-root",str(root)]
            env=os.environ | {"ANTON_T3_GEN_NS":",".join(namespaces)}
            result=subprocess.run(command,env=env,timeout=180)
            report=json.loads(args.output.read_text())
            result.check_returncode()
        report.update(state="complete",scratch_removed=not root.exists())
        save()
    except BaseException as error:
        report.update(state="failed",error_type=type(error).__name__)
        save()
        raise


if __name__=="__main__":
    main()
