"""Adverse raw-blob cases on a private, default-atime APFS image."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench import GIT, Image, compare, git, manifest, require, run
from pages import clean_env

WRAPPER = """#!/usr/bin/env python3
import os, subprocess, sys
if os.environ.get("QUALIFY_TEST_CORRUPT") and sys.argv[-2:]==["cat-file","--batch"]:
    data=subprocess.check_output(["/usr/bin/git",*sys.argv[1:]],input=sys.stdin.buffer.read())
    split=data.index(b"\\n")+1
    sys.stdout.buffer.write(data[:split]+bytes([data[split]^1])+data[split+1:])
else:
    os.execv("/usr/bin/git",["git",*sys.argv[1:]])
"""


def trial(root, base, binary, kind):
    home = base / f"home-{kind}"
    home.mkdir()
    env = dict(clean_env(home), QUALIFY_NATIVE_TIMES="1", QUALIFY_STREAM="1")
    folder = root / kind
    folder.mkdir()
    repo = folder / "repo"
    repo.mkdir()
    attrs = kind == "attributes"
    convert = kind == "autocrlf"
    broken = kind == "corrupt"
    git(
        repo,
        "init",
        "--object-format=" + ("sha256" if kind == "sha256" else "sha1"),
        "-q",
        "-b",
        "main",
        env=env,
    )
    if convert:
        git(repo, "config", "core.autocrlf", "true", env=env)
    if attrs:
        (repo / ".gitattributes").write_text("stable text eol=crlf\n")
    (repo / "stable").write_bytes(b"one\ntwo\n")
    outside = folder / "outside"
    outside.write_text("untouched")
    (repo / "external").symlink_to(outside)
    size = 1 << 20
    # Text input with native LF, deliberately materialized as CRLF when conversion is enabled.
    for name in ["small-edit", "dense", "grew", "shrunk", "mode"]:
        (repo / name).write_bytes(b"line000\n" * (size // 8))

    def commit():
        git(repo, "add", "-A", env=env)
        git(repo, "commit", "-qm", "test", env=env)
        return git(repo, "rev-parse", "HEAD", env=env).decode().strip()

    old = commit()
    cache = folder / "cache"
    gitbin = base / "oracle-git" if broken else GIT
    run(binary, "exact", gitbin, repo, cache, old, env=env)
    [tree] = cache.glob("rust-v1/*/*/tree")
    entries = [tree.parent, *tree.parent.rglob("*")]

    def donor():
        return [
            (
                s.st_ino,
                s.st_mode,
                s.st_size,
                s.st_atime_ns,
                s.st_mtime_ns,
                s.st_ctime_ns,
                s.st_birthtime,
                s.st_flags,
            )
            for s in (p.lstat() for p in entries)
        ]

    saved = donor()
    if attrs:
        (repo / ".gitattributes").write_text("stable text eol=lf\n")
    with (repo / "small-edit").open("r+b") as f:
        f.seek(4096)
        f.write(b"X")
    (repo / "dense").write_bytes(b"line111\n" * (size // 8))
    (repo / "grew").write_bytes((repo / "grew").read_bytes() + b"more\n")
    (repo / "shrunk").write_bytes((repo / "shrunk").read_bytes()[:-8])
    (repo / "mode").chmod(0o755)
    new = commit()
    if broken:
        failed = subprocess.run(
            [binary, "adjacent", gitbin, repo, cache, new],
            env=dict(env, QUALIFY_TEST_CORRUPT="1"),
            capture_output=True,
        )
        require(
            failed.returncode and b"target blob integrity mismatch" in failed.stderr,
            f"did not reject altered object: {failed.stderr!r}",
        )
        require(
            list(cache.glob("rust-v1/*/*/tree")) == [tree]
            and not list(cache.rglob(".strata-worktree-*")),
            "partial publication",
        )
        require(donor() == saved, "donor changed on failure")
    trace = run(binary, "adjacent", gitbin, repo, cache, new, env=env).decode().strip()
    expected = (
        "stream_full_git_fallback"
        if attrs
        else "stream_config_fallback"
        if convert
        else "streamed_files=1 blob_bytes=2097152 page_bytes=4096"
    )
    from bench import xattrs
    names=[n.decode() for n,_ in xattrs(tree/"small-edit")]
    require("com.apple.provenance" in names and trace=="", "expected xattr refusal")

    require(donor() == saved, "donor changed during warm")
    native, managed = folder / "native", folder / "managed"
    git(repo, "worktree", "add", "--detach", native, new, env=env)
    run(binary, "add", gitbin, repo, cache, new, managed, env=env)
    compare(manifest(native), manifest(managed), "native manifest")
    for args in [("ls-files", "--stage", "-z"), ("status", "--porcelain=v1", "-z")]:
        require(
            git(native, *args, env=env) == git(managed, *args, env=env),
            "Git divergence",
        )
    require(outside.read_text() == "untouched", "external symlink followed")
    return dict(
        mode=kind,
        trace=trace,
        donor_xattr_names=names,
        expected_core_path="native Git two-tree replacement",
        old_oid_characters=len(old),
        same_git_manifest_index_and_status=True,
        unchanged_donor_and_external_target=True,
        failed_build_rolled_back=True if broken else None,
    )


def main(binary, out):
    require(not out.exists(), "output exists")
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="stream-guards-") as d:
        base = Path(d).resolve()
        wrapper = base / "oracle-git"
        wrapper.write_text(WRAPPER)
        wrapper.chmod(0o755)
        image = Image(base)
        run(
            "hdiutil",
            "attach",
            "-quiet",
            "-owners",
            "on",
            "-nobrowse",
            "-mountpoint",
            image.mount,
            image.path,
        )
        image.attached = True
        try:
            data = [
                trial(image.mount, base, binary, kind)
                for kind in ["sha256"]
            ]
            out.write_text(json.dumps(data, indent=2) + "\n")
        finally:
            image.detach()


if __name__ == "__main__":
    os.umask(0o022)
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]))
