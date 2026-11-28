"""Check opt-in Cargo paths, resumption, budgets, existing Bun state and independent edits."""

import argparse
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile

from bun_maintain import PACKAGE, SIZE, fiemap, write


def test(root, binary):
    repo, peer, state = (root / name for name in ("main", "peer", "state"))
    env = {"HOME": str(root), "STRATA_HOME": str(state), "PATH": "/usr/bin:/bin",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "LANG": "C"}

    def run(*command, flags=None):
        return subprocess.run(command, env=env | (flags or {}), capture_output=True,
                              text=True, check=True, timeout=60).stdout

    def maintain(**flags):
        output = run(binary, "maintain", flags=flags)
        row, = [json.loads(line) for line in output.splitlines()]
        assert row["status"] in ("idle", "complete", "limited"), row
        return row

    run("git", "init", "-qb", "main", repo)
    (repo / ".gitignore").write_text("/target/\n/node_modules/\n")
    run("git", "-C", repo, "add", ".gitignore")
    run("git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "Fixture")
    run("git", "-C", repo, "worktree", "add", "-qb", "peer", peer)
    run(binary, "register", repo)
    rng = random.Random(184)
    data = rng.randbytes(SIZE)
    alt = rng.randbytes(SIZE)
    included = [Path("target/debug/deps/liba-aaa.rlib"), Path("target/release/deps/libb-bbb.rmeta")]
    excluded = [Path("target/debug/deps/ignored.o"), Path("target/debug/deps/sub/nested.rlib"),
                Path("target/debug/incremental/ignored.rmeta"), Path("target/other/deps/ignored.rlib"),
                Path("target/release/deps/diff.rlib"), Path("target/release/deps/hard.rlib")]
    bun = PACKAGE / "test"
    for path in [*included, *excluded, bun]:
        for directory in (repo, peer):
            entry = directory / path
            entry.parent.mkdir(parents=True, exist_ok=True)
            write(entry, alt if directory == peer and entry.name == "diff.rlib" else data)
    os.link(peer / excluded[-1], root / "held-hardlink")
    (peer / "target/release/deps/external.rlib").symlink_to(root / "held-hardlink")
    write(repo / "target/release/deps/external.rlib", data)
    for n in range(640):
        (peer / "target/debug/deps" / f"skip-{n:03}.d").touch()

    for p in included + excluded + [bun]:
        assert fiemap(repo / p) != fiemap(peer / p)
    assert "cargo_outputs" not in maintain()
    old = maintain(STRATA_BUN_OUTPUTS="1")
    assert "cargo_outputs" not in old and old["bun_outputs"]["bytes_accepted"] == SIZE
    for p in included:
        assert fiemap(repo / p) != fiemap(peer / p)

    passes = []
    for _ in range(24):
        row = maintain(STRATA_BUN_OUTPUTS="1", STRATA_CARGO_OUTPUTS="1")
        scans = list(row["cargo_outputs"].values())
        assert len(scans) == 2
        assert sum(s["directory_operations"] for s in [*scans, row["bun_outputs"]]) <= 512
        passes.append(row)
        if row["status"] == "idle":
            break
    assert passes[-1]["status"] == "idle" and any(r["limited"] for r in passes)
    for kind in ("debug", "release"):
        assert sum(r["cargo_outputs"][kind]["bytes_accepted"] for r in passes) == SIZE
    for p in included + [bun]:
        assert fiemap(repo / p) == fiemap(peer / p)
    for p in excluded:
        assert fiemap(repo / p) != fiemap(peer / p)
    assert (peer / excluded[-2]).read_bytes() == alt
    assert (root / "held-hardlink").read_bytes() == data
    before = (peer / included[0]).stat()
    write(peer / included[0], alt)
    assert (peer / included[0]).stat().st_ino == before.st_ino
    assert (peer / included[0]).read_bytes() == alt and (repo / included[0]).read_bytes() == data
    assert not run("git", "-C", peer, "status", "--porcelain")
    print(json.dumps(dict(passes=len(passes), both_profiles=True, edited_peer_isolated=True,
                          enabled_default=False, artifacts_accepted_bytes=2*SIZE)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--binary", required=True, type=Path)
    cli.add_argument("--parent", default=Path.home(), type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(dir=args.parent) as folder:
        test(Path(folder), args.binary.resolve(strict=True))
