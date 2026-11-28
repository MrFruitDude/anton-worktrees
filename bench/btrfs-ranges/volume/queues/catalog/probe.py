"""Measure native Git repacking on a private copy of the public promisor catalog."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import time

bench = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(bench))
import t3_source_corpus as corpus

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--source", type=Path, required=True)
parser.add_argument("--scratch", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--redelta", action="store_true")
parser.add_argument("--checkout-pairs", type=int, default=0)
args = parser.parse_args()
src = args.source.resolve(strict=True)
out = args.output.resolve()
assert not out.exists() and (src / "objects/pack").is_dir()
env = {
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "PATH": "/usr/bin:/bin",
    "LANG": "C",
    "GIT_TERMINAL_PROMPT": "0",
}


def run(repo, *args):
    return subprocess.check_output(
        ["/usr/bin/git", "-C", repo, *args], env=env, timeout=900
    )


def inventory(repo):
    objs = sorted(
        run(
            repo,
            "cat-file",
            "--batch-all-objects",
            "--unordered",
            "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        ).splitlines()
    )
    refs = run(repo, "for-each-ref", "--format=%(objectname) %(refname)")
    pack = repo / "objects/pack"
    files = list(pack.iterdir())
    return dict(
        objects=len(objs),
        inventory_sha256=hashlib.sha256(b"\n".join(objs)).hexdigest(),
        refs_sha256=hashlib.sha256(refs).hexdigest(),
        object_directory_bytes=sum(
            f.stat().st_size for f in (repo / "objects").rglob("*") if f.is_file()
        ),
        pack_file_bytes=sum(f.stat().st_size for f in files if f.suffix == ".pack"),
        index_file_bytes=sum(f.stat().st_size for f in files if f.suffix == ".idx"),
        promisor_packs=sum(1 for f in files if f.suffix == ".promisor"),
    )


with tempfile.TemporaryDirectory(
    dir=args.scratch.resolve(), prefix="private-pack-"
) as temp:
    repo = Path(temp) / "catalog.git"
    subprocess.run(["cp", "--reflink=always", "-a", "--", src, repo], check=True)
    control = Path(temp) / "original.git"
    if args.checkout_pairs:
        subprocess.run(["cp", "--reflink=always", "-a", "--", src, control], check=True)
    before = inventory(repo)
    cmd = [
        "-c",
        "pack.threads=1",
        "-c",
        "pack.windowMemory=96m",
        "repack",
        "-a",
        "-d",
        "-l",
        "--no-write-bitmap-index",
    ]
    if args.redelta:
        cmd.extend(["-f", "--window=50", "--depth=50"])
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    t = time.monotonic()
    run(repo, *cmd)
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    wall = time.monotonic() - t
    after = inventory(repo)
    assert (
        before["objects"] == after["objects"]
        and before["inventory_sha256"] == after["inventory_sha256"]
        and before["refs_sha256"] == after["refs_sha256"]
    )
    assert after["promisor_packs"] > 0
    for index in (repo / "objects/pack").glob("*.idx"):
        run(repo, "verify-pack", index)
    assert run(repo, "rev-parse", "HEAD") == run(src, "rev-parse", "HEAD")
    result = dict(
        git=run(repo, "--version").decode().strip(),
        options=cmd,
        before=before,
        after=after,
        elapsed_s=wall,
        cpu_s=(used.ru_utime + used.ru_stime) - (ru.ru_utime + ru.ru_stime),
        repack_input_block_units=used.ru_inblock - ru.ru_inblock,
        repack_output_block_units=used.ru_oublock - ru.ru_oublock,
        all_new_packs_verified=True,
        network_disabled=True,
        byte_scope="logical regular files in the Git object directory",
    )
    if args.checkout_pairs:
        records = []
        expected = "6c1f6c3ae79685c118c5afac3e0016b2ecbadf8935070f7904d8ad83eca10c0b"
        for pair in range(args.checkout_pairs):
            arms = [("original", control), ("repacked", repo)]
            if pair % 2:
                arms.reverse()
            for label, catalog in arms:
                target = Path(temp) / "checkout"
                start = time.monotonic()
                before = resource.getrusage(resource.RUSAGE_CHILDREN)
                run(
                    catalog,
                    "worktree",
                    "add",
                    "-q",
                    "--detach",
                    "--no-checkout",
                    target,
                    corpus.REVISION,
                )
                corpus.sparse_config(target, env)
                run(target, "checkout", "-q", "--detach", corpus.REVISION)
                assert not run(target, "status", "--porcelain")
                after = resource.getrusage(resource.RUSAGE_CHILDREN)
                duration = time.monotonic() - start
                manifest = corpus.manifest(target, env, verify_contents=True)
                assert (
                    manifest["index_manifest_sha256"] == expected
                    and manifest["regular_files"] == 6022
                )
                assert not manifest["content_mismatches"]
                records.append(
                    dict(
                        pair=pair,
                        arm=label,
                        wall_s=duration,
                        user_s=after.ru_utime - before.ru_utime,
                        system_s=after.ru_stime - before.ru_stime,
                        input_block_units=after.ru_inblock - before.ru_inblock,
                        output_block_units=after.ru_oublock - before.ru_oublock,
                        files_verified=6022,
                        manifest=expected,
                    )
                )
                run(catalog, "worktree", "remove", target)
        result["checkout_and_first_status"] = records
    out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
