"""Inventory eligible Cargo outputs in the existing public Anton Git family."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess


def sha(file):
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NOATIME", 0)
    with os.fdopen(os.open(file, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
        assert (before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns)
        return digest


def inventory(repo):
    raw = subprocess.check_output(["git", "-C", repo, "worktree", "list", "--porcelain", "-z"])
    git = []
    for item in raw.split(b"\0"):
        if item.startswith(b"worktree "):
            git.append(dict(root=os.fsdecode(item[9:])))
        elif item.startswith(b"HEAD "):
            git[-1]["head"] = item[5:].decode()
    exclusions = Counter()
    groups = []
    for source in git:
        tree = Path(source["root"])
        files = {}
        for profile in ("debug", "release"):
            build_root = tree / "target" / profile
            patterns = ("deps/lib*.*", "build/*/*/out/lib*.*")
            for name in patterns:
                for file in sorted(build_root.glob(name)):
                    if file.suffix not in {".rlib", ".rmeta"}:
                        continue
                    rel = file.relative_to(tree)
                    if any((tree / Path(*rel.parts[:i])).is_symlink() for i in range(1, len(rel.parts)+1)):
                        exclusions["symlink"] += 1
                        continue
                    if rel.parts[2] == "build":
                        package, unit = rel.parts[3:5]
                        valid = (re.fullmatch(r"[\w-]+", package) and re.fullmatch(r"[0-9a-f]{16}", unit)
                                 and re.fullmatch(rf"lib\w+-{unit}", file.stem))
                        if not valid:
                            exclusions["unsupported_build_unit"] += 1
                            continue
                    meta = file.stat()
                    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.getuid():
                        exclusions["not_single_link_user_regular"] += 1
                        continue
                    if not (64 << 10 <= meta.st_size <= 256 << 20):
                        exclusions["size_outside_worker_policy"] += 1
                        continue
                    files[str(rel)] = {"bytes": meta.st_size, "sha256": sha(file)}
        if files:
            groups.append(dict(label=tree.name, **source, files=files))
    content = defaultdict(list)
    for i, group in enumerate(groups):
        for path, item in group["files"].items():
            content[path, item["sha256"], item["bytes"]].append(i)
    records = [(i, path, item) for i, group in enumerate(groups) for path, item in group["files"].items()]
    return dict(groups=groups, total_family_worktrees=len(git), eligible_worktrees=len(groups),
                copies=len(records), logical_bytes=sum(row["bytes"] for _,_,row in records),
                unique_relative_content_groups=len(content),
                repeated_exact_groups=sum(len(ids)>1 for ids in content.values()),
                duplicate_logical_upper_bound=sum((len(ids)-1)*key[2] for key,ids in content.items()),
                unique_content_count=len({row["sha256"] for _,_,row in records}),
                exclusions=dict(exclusions))


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    result=inventory(a.repo.resolve())
    a.output.write_text(json.dumps(result,indent=2)+"\n")
    print({k:v for k,v in result.items() if k!="groups"},flush=True)
