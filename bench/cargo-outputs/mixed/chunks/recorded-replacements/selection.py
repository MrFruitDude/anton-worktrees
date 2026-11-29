"""Check which actual differences across worktrees fit the equal-length checkpoint model."""
import argparse
from collections import Counter, defaultdict
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


def run(tool, *args):
    start = time.monotonic()
    data = subprocess.run([tool, *args], capture_output=True, text=True, check=True)
    return dict(measured_wall_s=time.monotonic() - start, **json.loads(data.stdout))


def read_input(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME | os.O_NOFOLLOW), "rb")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("manifest","archive","tool","scratch","result"):
        p.add_argument("--" + key, type=Path, required=True)
    args=p.parse_args()
    if args.result.exists():
        p.error("new result path required")
    groups=json.loads(args.manifest.read_bytes())["groups"]
    kinds=Counter()
    choices=defaultdict(list)
    for (i, left),(j, right) in itertools.combinations(enumerate(groups),2):
        for rel in sorted(left["files"].keys() | right["files"].keys()):
            x,y=left["files"].get(rel),right["files"].get(rel)
            if x is None or y is None:
                kinds["present_in_one_tree"]+=1
            elif x["sha256"]==y["sha256"]:
                kinds["unchanged"]+=1
            elif x["bytes"]!=y["bytes"]:
                kinds["changed_length"]+=1
            else:
                kinds["changed_equal_length"]+=1
                choices[i,rel].append(j)
    with tempfile.TemporaryDirectory(prefix="recorded-replacements-", dir=args.scratch) as tmp:
        root=Path(tmp)
        upper=root/"uppers"
        upper.mkdir()
        expected=[]
        for (i,rel),indexes in sorted(choices.items()):
            j=min(indexes)
            relative=Path(rel)
            assert relative.parts[0]=="target" and ".." not in relative.parts
            name=f"tree-{i:02}/{rel}"
            dst=upper/f"upper-{i:02}"/relative.relative_to("target")
            dst.parent.mkdir(exist_ok=True,parents=True)
            with read_input(Path(groups[j]["root"])/rel) as src, dst.open("xb") as out:
                shutil.copyfileobj(src,out)
            other=groups[j]["files"][rel]
            with dst.open("rb") as verify:
                assert hashlib.file_digest(verify,"sha256").hexdigest()==other["sha256"]
            original=groups[i]["files"][rel]
            expected.append(dict(path=name, before=original["sha256"], after=other["sha256"], bytes=other["bytes"]))
        oracle=root/"expected.json"
        oracle.write_text(json.dumps(expected))
        delta=root/"changes.side"
        pack=run(args.tool,"pack",args.archive,upper,oracle,delta)
        target=root/"restore"
        restore=run(args.tool,"restore",args.archive,delta,target)
        for change in expected:
            with (target/change["path"]).open("rb") as f:
                assert hashlib.file_digest(f,"sha256").hexdigest()==change["after"]
        assert restore["files"]==len(expected)
        result=dict(state="COMPLETE",tree_pairs=len(groups)*(len(groups)-1)//2,counts=kinds,
                    unique_source_paths_replaced=len(expected), full_replacement_bytes=sum(x["bytes"] for x in expected),
                    sidecar_bytes=delta.stat().st_size,sidecar_ext4_allocated_bytes=512*delta.stat().st_blocks,
                    pack=pack,restore=restore, verified_changed_paths=len(expected),
                    manifest_sha256=hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
                    selection="For every lower-ordinal tree/path with at least one same-size differing object at the same path, use the first higher-ordinal matching tree.",
                    scope="Pairs are combinations of observed worktree snapshots, not a history of a real build.")
        args.result.write_text(json.dumps(result,indent=2)+"\n")


if __name__=="__main__":
    main()
