"""Inventory all tracked blobs in the pinned public T3 source fixture."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

ARCHIVE_SHA = "d1818d3def42cad7f5086ea7735af937bbbf89a161a408faea3bb8cd142ea789"
TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
FILES = 6001
MIN_BYTES = 64 << 10


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def environment(root):
    home = root / "home"
    home.mkdir()
    return dict(HOME=str(home), PATH="/usr/bin:/bin", LC_ALL="C",
                GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                GIT_OPTIONAL_LOCKS="0", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
                GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")


def git(repo, env, *args, stdin=None, input=None, stdout=subprocess.PIPE):
    if stdin is None and input is None:
        stdin = subprocess.DEVNULL
    proc = subprocess.run(["/usr/bin/git", "-C", repo, *args], env=env, stdin=stdin,
                          input=input, stdout=stdout, stderr=subprocess.PIPE)
    if proc.returncode:
        raise RuntimeError(f"git {args[0]} failed: {proc.stderr.decode(errors='replace')}")
    return proc.stdout


def prepare(repo, env, archive):
    assert digest(archive) == ARCHIVE_SHA
    repo.mkdir()
    with tarfile.open(archive) as source:
        source.extractall(repo, filter="data")
    git(repo, env, "init", "-qb", "main", "--object-format=sha1")
    git(repo, env, "config", "gc.auto", "0")
    git(repo, env, "add", "-f", ".")
    git(repo, env, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "T3")
    assert git(repo, env, "rev-parse", "HEAD^{tree}").decode().strip() == TREE
    rows = []
    for entry in git(repo, env, "ls-tree", "-r", "-z", "HEAD").decode().split("\0"):
        if entry:
            info, path = entry.split("\t", 1)
            mode, kind, oid = info.split()
            assert kind == "blob"
            rows.append((mode, oid, path))
    assert len(rows) == FILES
    return rows


def native_pack(repo, env, output, oids=None):
    args = ("--all",) if oids is None else ()
    request = None if oids is None else ("\n".join(oids) + "\n").encode()
    with output.open("wb") as stream:
        git(repo, env, "pack-objects", "--stdout", *args, input=request, stdout=stream)


def eligible(row, minimum=MIN_BYTES):
    return row["regular"] and row["content_bytes"] >= minimum and (
        10 * row["packed_entry_bytes"] >= 9 * row["content_bytes"]
    )


def inventory(repo, env, paths):
    pack = repo.parent / "inventory.pack"
    native_pack(repo, env, pack)
    git(repo, env, "index-pack", "--strict", pack)
    native_sizes = {}
    for line in git(repo, env, "verify-pack", "-v", pack.with_suffix(".idx")).decode().splitlines():
        fields = line.split()
        if len(fields) >= 5 and re.fullmatch("[a-f0-9]{40}", fields[0]):
            native_sizes[fields[0]] = (int(fields[3]), len(fields) > 5)
    by_oid = {}
    for mode, oid, path in paths:
        row = by_oid.setdefault(oid, dict(oid=oid, paths=[], regular=False))
        row["paths"].append(path)
        row["regular"] |= mode in {"100644", "100755"}
    request = ("\n".join(sorted(by_oid)) + "\n").encode()
    by_size = git(repo, env, "cat-file", "--batch-check", input=request).decode().splitlines()
    for line in by_size:
        oid, kind, size = line.split()
        assert kind == "blob"
        row = by_oid[oid]
        row["content_bytes"] = int(size)
        row["packed_entry_bytes"], row["delta"] = native_sizes[oid]
        row["selected"] = eligible(row)
    assert len(by_size) == len(by_oid)
    rows = [by_oid[oid] for oid in sorted(by_oid)]
    groups = {
        "all_unique": rows,
        "at_least_64_kib": [row for row in rows if row["content_bytes"] >= MIN_BYTES],
        "eligible": [row for row in rows if row["selected"]],
        "below_64_kib": [row for row in rows if row["content_bytes"] < MIN_BYTES],
    }
    totals = {name: dict(blobs=len(group),
                         content_bytes=sum(row["content_bytes"] for row in group),
                         packed_entry_bytes=sum(row["packed_entry_bytes"] for row in group))
              for name, group in groups.items()}
    pack.unlink()
    pack.with_suffix(".idx").unlink()
    return dict(source_archive_sha256=ARCHIVE_SHA, git_tree=TREE, tracked_paths=len(paths),
                method="git pack-objects --all; verify-pack packed entry bytes including deltas; cat-file full sizes",
                git_version=git(repo, env, "--version").decode().strip(),
                minimum_content_bytes=MIN_BYTES, minimum_packed_ratio=0.9,
                tracked_path_content_bytes=sum(by_oid[oid]["content_bytes"] for _, oid, _ in paths),
                totals=totals, blobs=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="public-pack-inventory-", dir=args.scratch) as directory:
        root = Path(directory)
        env = environment(root)
        repo = root / "repo"
        result = inventory(repo, env, prepare(repo, env, args.archive))
    with args.output.open("x") as stream:
        json.dump(result, stream, separators=(",", ":"))
        stream.write("\n")


if __name__ == "__main__":
    main()
