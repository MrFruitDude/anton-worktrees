#!/usr/bin/env python3
"""Compare native Git index versions while keeping linked checkout payloads fixed."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import struct
import subprocess
import tempfile
import time

FIXTURE_BUNDLE = "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
FIXTURE_HEAD = "81adb3dd7b0da1d9ccdd0f2fadd6af308a50c974"
FIXTURE_TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
FILES = 6001
STATUS = ("--no-optional-locks", "status", "--porcelain=v1", "-z")
LIST = ("ls-files", "--stage", "-z")


def run(*args, cwd=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"{args}: {result.stderr.decode(errors='replace')}")
    return result.stdout


def cmd(repo, *args):
    return run("git", *args, cwd=repo)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def measure(repo, args, expected):
    start = time.perf_counter_ns()
    out = cmd(repo, *args)
    elapsed = time.perf_counter_ns() - start
    assert out == expected, (args, out[:200], expected[:200])
    return round(elapsed / 1e6, 3)


def index_path(tree):
    path = cmd(tree, "rev-parse", "--path-format=absolute", "--git-path", "index")
    return Path(os.fsdecode(path.strip()))


def index_version(path):
    with path.open("rb") as stream:
        magic, version, count = struct.unpack(">4sII", stream.read(12))
    assert magic == b"DIRC" and count == FILES
    return version


def index_evidence(path, version, policy):
    with path.open("rb") as stream:
        os.fsync(stream.fileno())
        data = stream.read()
        info = os.fstat(stream.fileno())
    assert struct.unpack(">4sII", data[:12]) == (b"DIRC", version, FILES)
    assert hashlib.sha1(data[:-20]).digest() == data[-20:]
    attrs = run("lsattr", "-d", path).decode().split()[0]
    extents = run("filefrag", "-v", path).decode()
    flags = [
        sorted(match.group(1).split(","))
        for line in extents.splitlines()
        if (match := re.search(r"^\s*\d+:.*?\s([a-z_]+(?:,[a-z_]+)*)\s*$", line))
    ]
    assert flags and any("last" in extent for extent in flags), extents
    assert not any({"shared", "delalloc", "unknown_loc", "unwritten"} & set(row) for row in flags), extents
    assert ("m" in attrs) == (policy == "none")
    if policy == "none":
        assert not any("encoded" in row for row in flags), extents
    return {
        "version": version, "entries": FILES, "logical_bytes": len(data),
        "stat_allocated_bytes": info.st_blocks * 512,
        "inode_flags": attrs, "fiemap_flags": flags,
    }


def parser_probe(bundle, root):
    """Run the distributed parser and its original constants without booting the app."""
    package = bundle.read_text()
    opening = package.index("function parseIndex(bytes) {")
    ending = package.index("function kindForMode(", opening)
    function = package[opening:ending]
    names = (
        "ENTRY_FIXED_BYTES", "SHA1_BYTES", "FLAG_EXTENDED", "FLAG_NAME_LENGTH",
        "EXTENDED_SKIP_WORKTREE", "UNSAFE_EXTENSIONS", "decoder$2",
    )
    constants = []
    init = package.index("var init_gitIndexStat =", ending)
    declarations = package[init:package.index("\n}));", init)]
    for name in names:
        pattern = r"^\t" + re.escape(name) + r" = .*?;$"
        constants.append("const " + re.search(pattern, declarations, re.MULTILINE | re.DOTALL).group().strip())
    harness = root / "parse-index.mjs"
    harness.write_text(
        'import * as Crypto from "node:crypto";\n'
        'import { readFileSync } from "node:fs";\n'
        + "\n".join(constants) + "\n" + function
        + "\nconsole.log(JSON.stringify(parseIndex(readFileSync(process.argv[2]))?.entries.length ?? null));\n"
    )
    return harness, digest(package.encode())


def edit_control(tree, version, expected, logical_entries):
    path = os.fsdecode(logical_entries.split(b"\x00", 1)[0].split(b"\t", 1)[1])
    tracked = tree / path
    with tracked.open("ab") as stream:
        stream.write(b"\nindex format benchmark\n")
    assert cmd(tree, *STATUS) == b" M " + os.fsencode(path) + b"\x00"
    cmd(tree, "add", "--", path)
    assert cmd(tree, *STATUS) == b"M  " + os.fsencode(path) + b"\x00"
    assert cmd(tree, *LIST) != logical_entries
    cmd(tree, "restore", "--staged", "--worktree", "--", path)
    assert cmd(tree, *STATUS) == b""
    assert cmd(tree, *LIST) == logical_entries
    assert cmd(tree, "rev-parse", "HEAD^{tree}").strip() == expected
    assert index_version(index_path(tree)) == version


def trial(root, bundle, policy, order, parser):
    run("btrfs", "property", "set", root, "compression", policy)
    assert run("btrfs", "property", "get", root, "compression").decode().strip() == f"compression={policy}"
    repo = root / "primary"
    run("git", "clone", "--quiet", "--no-checkout", "--branch", "main", bundle, repo)
    for name, value in (
        ("core.fsmonitor", "false"), ("core.untrackedCache", "false"),
        ("core.splitIndex", "false"), ("index.skipHash", "false"),
        ("index.threads", "1"), ("index.version", str(order[0])),
    ):
        cmd(repo, "config", name, value)
    assert cmd(repo, "rev-parse", "HEAD").decode().strip() == FIXTURE_HEAD
    cmd(repo, "reset", "--hard", "HEAD")
    logical_entries = cmd(repo, *LIST)
    assert logical_entries.count(b"\x00") == FILES
    assert cmd(repo, "rev-parse", "HEAD^{tree}").decode().strip() == FIXTURE_TREE
    trees = [repo]
    for i in (1, 2):
        branch = f"control-{i}"
        tree = root / branch
        cmd(repo, "worktree", "add", "--quiet", "-b", branch, tree, FIXTURE_HEAD)
        assert cmd(tree, "branch", "--show-current").decode().strip() == branch
        trees.append(tree)
    assert len(cmd(repo, "worktree", "list", "--porcelain").split(b"worktree ")) == 4
    creation_versions = [index_version(index_path(tree)) for tree in trees]
    assert creation_versions == [order[0]] * len(trees)

    rows = []
    for version in order:
        cmd(repo, "config", "index.version", str(version))
        # Git can skip writing when the requested index version is already present.
        # Convert away and back as needed so both arms get a fresh native index.
        for tree in trees:
            index = index_path(tree)
            if index_version(index) == version:
                cmd(tree, "update-index", "--index-version", str(6 - version))
            previous_inode = index.stat().st_ino
            cmd(tree, "update-index", "--index-version", str(version))
            assert index.stat().st_ino != previous_inode
        evidence = []
        for tree in trees:
            index = index_path(tree)
            row = index_evidence(index, version, policy)
            accepted = json.loads(run("node", parser, index))
            assert accepted == (FILES if version == 2 else None)
            row["t3_parser_entries"] = accepted
            row["list_ms"] = [measure(tree, LIST, logical_entries) for _ in range(3)]
            row["clean_status_ms"] = [measure(tree, STATUS, b"") for _ in range(3)]
            if policy == "zstd":
                run("btrfs", "filesystem", "defragment", "-czstd", "-f", index)
                row["after_explicit_zstd_defrag"] = index_evidence(index, version, policy)
            edit_control(tree, version, FIXTURE_TREE.encode(), logical_entries)
            row["edit_stage_restore"] = "passed"
            evidence.append(row)
        rows.append({"version": version, "indexes": evidence})
    return {
        "policy": policy, "order": order, "creation_versions": creation_versions,
        "entries_sha256": digest(logical_entries), "arms": rows,
    }


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--fixture-bundle", type=Path, required=True)
    arg.add_argument("--t3-js", type=Path, required=True)
    arg.add_argument("--scratch", type=Path, required=True)
    arg.add_argument("--output", type=Path, required=True)
    a = arg.parse_args()
    bundle = a.fixture_bundle.resolve()
    assert digest(bundle.read_bytes()) == FIXTURE_BUNDLE
    assert run("findmnt", "--noheadings", "--output", "FSTYPE", "--target", a.scratch).strip() == b"btrfs"
    report = {
        "git": run("git", "--version").decode().strip(),
        "kernel": platform.release(), "architecture": platform.machine(),
        "mount_compression": re.findall(
            r"\bcompress(?:-force)?=[^,\n]+",
            run("findmnt", "--noheadings", "--output", "OPTIONS", "--target", a.scratch).decode(),
        ),
        "fixture": {"tree": FIXTURE_TREE, "head": FIXTURE_HEAD, "bundle_sha256": FIXTURE_BUNDLE},
        "pairs": [],
    }
    with tempfile.TemporaryDirectory(dir=a.scratch) as staging:
        parser, sha = parser_probe(a.t3_js, Path(staging))
        report["t3_parser_bundle_sha256"] = sha
        for block in range(4):
            policies = ("none", "zstd") if block % 2 == 0 else ("zstd", "none")
            for policy in policies:
                order = [2, 4] if block % 2 == 0 else [4, 2]
                with tempfile.TemporaryDirectory(dir=staging) as pair:
                    row = trial(Path(pair), bundle, policy, order, parser)
                    row["block"] = block + 1
                    report["pairs"].append(row)
                    print(policy, order, "passed", flush=True)
    a.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
