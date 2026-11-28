#!/usr/bin/env python3
"""Build the pinned sparse public T3 fixture used by the RC2 checkout runs."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile

URL = "https://github.com/pingdotgg/t3code.git"
REV = "c48413adf9ccba9aace252012155bdc8e99b9e5a"
PATHS = ("packages", "apps/web/src", "apps/server/src", "apps/desktop/src")


def run(*args, cwd=None):
    return subprocess.run(["git", *map(str, args)], cwd=cwd, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def _present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def manifest(root, names):
    h = hashlib.sha256()
    total = 0
    rows = []
    for raw in names:
        path = root / os.fsdecode(raw)
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode):
            data = os.fsencode(os.readlink(path))
        elif stat.S_ISREG(st.st_mode):
            data = path.read_bytes()
        else:
            continue
        total += len(data)
        h.update(raw + b"\0" + st.st_mode.to_bytes(4, "big") + hashlib.sha256(data).digest())
        rows.append(raw.decode("utf-8", "surrogateescape"))
    return {"files": len(rows), "logical_bytes": total, "manifest_sha256": h.hexdigest()}


def copy_tree(source, destination, names):
    destination.mkdir(parents=True)
    for raw in names:
        src = source / os.fsdecode(raw)
        try:
            st = src.lstat()
        except FileNotFoundError:
            continue
        dst = destination / os.fsdecode(raw)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if stat.S_ISLNK(st.st_mode):
            os.symlink(os.readlink(src), dst)
        elif stat.S_ISREG(st.st_mode):
            shutil.copyfile(src, dst)
            os.chmod(dst, stat.S_IMODE(st.st_mode))


def write_archive(root, names, target):
    with target.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as gz:
            with tarfile.open(fileobj=gz, mode="w") as tar:
                for name in names:
                    path = root / os.fsdecode(name)
                    try:
                        st = path.lstat()
                    except FileNotFoundError:
                        continue
                    info = tarfile.TarInfo(os.fsdecode(name))
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mtime = 0
                    info.mode = stat.S_IMODE(st.st_mode)
                    if stat.S_ISLNK(st.st_mode):
                        info.type = tarfile.SYMTYPE
                        info.linkname = os.readlink(path)
                        tar.addfile(info)
                    elif stat.S_ISREG(st.st_mode):
                        info.size = st.st_size
                        with path.open("rb") as stream:
                            tar.addfile(info, stream)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("output", type=Path, help="empty or new output directory")
    args = ap.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit(f"output directory must be empty: {out}")
    with tempfile.TemporaryDirectory(prefix="t3-rc2-source-") as temp:
        checkout = Path(temp) / "upstream"
        run("clone", "--filter=blob:none", "--no-checkout", "--depth=1", URL, checkout)
        run("sparse-checkout", "init", "--cone", cwd=checkout)
        run("sparse-checkout", "set", *PATHS, cwd=checkout)
        run("fetch", "--filter=blob:none", "--depth=1", "origin", REV, cwd=checkout)
        run("checkout", "--detach", REV, cwd=checkout)
        names = run("ls-files", "-z", cwd=checkout).split(b"\0")
        # The published source fixture omitted most root-level cone files, retaining the lockfile and package
        # manifest, plus selected directories and their ancestor files.
        names = sorted(name for name in names if name and (b"/" in name or name in {b"pnpm-lock.yaml", b".gitattributes"})
                       and _present(checkout / os.fsdecode(name)))
        upstream = manifest(checkout, names)
        tree = run("rev-parse", f"{REV}^{{tree}}", cwd=checkout).decode().strip()
        selected = {}
        for path in PATHS:
            oid = run("rev-parse", f"{REV}:{path}", cwd=checkout).decode().strip()
            selected[path] = oid

        fixture = out / "source.bundle"
        copy_tree(checkout, fixture, names)
        run("init", "--quiet", "-b", "main", fixture)
        run("-C", fixture, "config", "user.name", "RC2 fixture builder")
        run("-C", fixture, "config", "user.email", "fixture@example.invalid")
        run("-C", fixture, "add", "--force", ".")
        run("-C", fixture, "commit", "--quiet", "-m", f"T3 sparse source {REV}")
        run("-C", fixture, "repack", "-adq")
        fixture_tree = run("-C", fixture, "rev-parse", "HEAD^{tree}").decode().strip()
        fixture_names = run("-C", fixture, "ls-files", "-z").split(b"\0")
        fixture_manifest = manifest(fixture, [name for name in fixture_names if name])
        write_archive(fixture, [name for name in fixture_names if name], out / "t3-source.tgz")
        report = {
            "source_url": URL,
            "source_commit": REV,
            "source_tree": tree,
            "selected_path_trees": selected,
            "sparse_paths": list(PATHS),
            "materialized_source": upstream,
            "source_bundle_tree": fixture_tree,
            "source_bundle": fixture_manifest,
            "archive_sha256": hashlib.sha256((out / "t3-source.tgz").read_bytes()).hexdigest(),
        }
        (out / "manifest.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({k: report[k] for k in (
            "source_commit", "source_tree", "selected_path_trees", "materialized_source",
            "source_bundle_tree", "source_bundle", "archive_sha256")}, indent=2))


if __name__ == "__main__":
    main()
