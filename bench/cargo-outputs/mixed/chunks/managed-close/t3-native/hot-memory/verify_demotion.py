"""Check unbuffered readers, then restart a retained rename without the tmpfs lower."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

HERE=Path(__file__).resolve().parent
S=runpy.run_path(str(HERE/"verify.py"))


def views(root):
    root.mkdir()
    trees=[root/f"tree-{i:02}" for i in S["TREES"]]
    for tree in trees:
        (tree/"target").mkdir(parents=True)
    return trees


def mutation(tree,relative):
    file=tree/relative
    before=S["ids"](file.stat())
    fd=os.open(file,os.O_RDONLY)
    try:
        initial=os.pread(fd,1,0)
        changed=bytes([initial[0]^1])
        out=os.open(file,os.O_RDWR)
        try:
            assert os.pwrite(out,changed,0)==1
            os.fsync(out)
        finally:
            os.close(out)
        assert file.read_bytes()[:1]==changed
        visible=os.pread(fd,1,0)==changed
        after=S["ids"](file.stat())
        renamed=file.with_name("renamed.rlib")
        file.rename(renamed)
        final=S["ids"](renamed.stat())
        assert not file.exists() and before==after==final
        return dict(open_descriptor_saw_write=visible,identity_before=before,
                    identity_after_copy_up=after,identity_after_rename=final,
                    writer_sha256=S["DIGEST"](renamed))
    finally:
        os.close(fd)


def exercise(args,root):
    staging=root/"staging"
    p=json.loads((staging/"private.json").read_text())
    relative,expected,cold=(p[k] for k in ("relative","attrs","cold"))
    for row in [*expected,cold]:
        row.update(uid=os.geteuid(),gid=os.getegid())
    expected[0].update(mode=0o640,mtime_ns=expected[0]["mtime_ns"]+123)
    base,active=S["PREV"]["build_generation"](args,root,staging,relative,expected[0],
                                                {"one_time_managed_preparation":{}})
    report={}
    with S["hot_lower"](args,root,base,relative,expected,{}) as hot:
        for mode in ("native","archive","tmpfs"):
            case=root/f"control-{mode}"
            trees=views(case)
            layers=active
            if mode=="archive":
                layers=case/"separate-test-layers"
                layers.mkdir()
            with S["session"](args,case,staging,mode,base,layers,relative,expected,trees,hot,"before"):
                report[mode]=mutation(trees[0],relative)
                assert S["RECORD"](trees[1]/relative)==expected[1]
        retained=root/"retained"
        output=S["RUN"](args.packer,"close-next",base,retained)
        receipt=json.loads(output)
        assert receipt["outcome"]=="retained" and Path(receipt["layers"])==active
    assert not os.path.ismount(hot)
    with S["session"](args,case,staging,"archive",retained,active,relative,expected,trees,None,"after-demotion"):
        writer=trees[0]/relative
        assert not writer.exists()
        assert S["DIGEST"](writer.with_name("renamed.rlib"))==report["tmpfs"]["writer_sha256"]
        assert S["RECORD"](trees[0]/S["COLD"])==cold
        for i in S["TREES"][1:]:
            assert S["RECORD"](trees[i]/relative)==expected[i]
    report["demotion"]=dict(tmpfs_unmounted=True,archive_only_reopen=True,retained_rename_and_siblings_verified=True)
    print(json.dumps(report))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("writer","packer","mount","inventory","scratch"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--private-root",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    for name,value in vars(args).items():
        if isinstance(value,Path):
            setattr(args,name,value.resolve(strict=True))
    namespace=os.readlink("/proc/self/ns/mnt")
    if args.private_root:
        assert os.environ["ANTON_HOT_DEMOTION_NS"]!=namespace
        exercise(args,args.private_root)
        return
    with tempfile.TemporaryDirectory(prefix="hot-drop-",dir=args.scratch) as directory:
        root=Path(directory)
        stage=root/"staging"
        stage.mkdir()
        S["stage"](args,stage,{})
        child=subprocess.run(["unshare","-Urnm","--propagation","private","--",
                              sys.executable,"-B",*sys.argv,"--private-root",str(root)],
                             check=True,capture_output=True,text=True,timeout=60,
                             env=os.environ|{"ANTON_HOT_DEMOTION_NS":namespace})
        data=json.loads(child.stdout)
    data.update(scratch_removed=not root.exists(),
                helper_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    print(json.dumps(data,indent=2))


if __name__=="__main__":
    main()
