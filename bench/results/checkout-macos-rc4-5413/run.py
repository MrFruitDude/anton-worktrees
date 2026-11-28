#!/usr/bin/env python3
"""Qualify T3 nightly .5413 with Anton RC4 on APFS."""
import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import json

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import t3_builtin_cache as bench

T3_COMMIT = "e5e6ac0e2c6d464db7280af67f343e10c6b621d7"
ANTON_COMMIT = "ca43300bcec8f8c72829fcc3ee4c5fbdb619318e"
FIXTURE_TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
FIXTURE_MANIFEST = "07b61ab1e8d0661689052d75ece5f79373ac9f37f4990babbfe5f528b2499863"
FIXTURE_BUNDLE = "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
FILES = 6001
BYTES = 114354961
SHA256 = {
    "t3": "d87544dd9f34ec6337c74e01a684a2dd97de10f75b37e9d8f8d4d7aca5c2a1fe",
    "t3_archive": "7de6e07724b864e2f0f25df27adb819c54f371041e04ad4fa3672e0fb4969331",
    "anton": "22dca8542d31aa27200da43ebf8d9c86d46fe1bb5d81511460a401b9a7dea4f1",
    "anton_archive": "309e9aaa1a172ab88b8b5c26e559b32a77699cfc4198368895f0e984e603b27d",
}


def validate(row, arm, head):
    assert row["head"] == head and row["fixture_tree"] == FIXTURE_TREE
    assert row["fixture_sha256"] == FIXTURE_MANIFEST and row["regular_files"] == FILES
    assert row["default_setting"] is False and row["server_fast_checkout_capability"] is True
    assert row["readback_setting"] is (arm == "builtin")
    for index, request in enumerate(row["creates"]):
        hit = arm != "stock" and index > 0
        assert request["index"] == index and request["branch"] == f"bench-{index}"
        assert request["checksum"] == FIXTURE_MANIFEST and not request["status"]
        assert request["cache_published_before"] is hit
        assert request["cache_published_after"] is (arm != "stock")
        assert request["cache_entries"] == int(arm != "stock")
        assert request["seed_hits"] == int(arm == "anton" and hit)
        proof = request["storage"]
        assert proof["tracked_regular_files"] == FILES
        assert proof["cache_payload_shared_by_checkout"][index] == (FILES if hit else 0)
        request["observed_cache_hit"] = hit
    assert len(row["creates"]) == 4
    if arm == "anton":
        assert row["warm_command_output"] == [{"requested_warm": True}, {"warm": True}]


def check_edit(git, folder, path):
    """Edit a repeated checkout and verify all siblings and the source independently."""
    repo = folder / "fixture"
    env = {"HOME": str(folder / "home"), "PATH": path, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "LANG": "C"}

    def native(root, *args):
        return subprocess.check_output([git, "-C", root, *args], env=env)

    trees = {
        native(p, "branch", "--show-current").decode().strip(): p
        for p in (folder / "profile/worktrees/fixture").iterdir() if p.is_dir()
    }
    assert set(trees) == {f"bench-{i}" for i in range(4)}
    edited = trees.pop("bench-3")
    paths = native(repo, "ls-files", "-z").decode().split("\0")
    rel = next(name for name in paths if name.startswith("apps/server/src/") and name.endswith(".ts"))
    sample = edited / rel
    original = sample.read_bytes()
    patch = b"\n// Disposable checkout verification.\n"
    with sample.open("ab") as stream:
        stream.write(patch)
    assert sample.read_bytes() == original + patch
    assert native(edited, "status", "--porcelain=v1") == f" M {rel}\n".encode()
    for peer in (repo, *trees.values()):
        assert (peer / rel).read_bytes() == original
        assert native(peer, "status", "--porcelain=v1") == b""
    native(edited, "restore", "--", rel)
    assert native(edited, "status", "--porcelain=v1") == b""
    assert bench.manifest(edited) == FIXTURE_MANIFEST
    return dict(branch="bench-3", file=rel, peers_unchanged=4, restored_manifest=FIXTURE_MANIFEST)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "anton", "scratch", "fixture", "output", "t3-archive", "anton-archive"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--fixture-bundle", type=Path)
    p.add_argument("--node", required=True)
    p.add_argument("--path", required=True)
    a = p.parse_args()
    for name in ("t3", "anton", "scratch", "fixture", "t3_archive", "anton_archive"):
        setattr(a, name, getattr(a, name).resolve(strict=True))
    a.rust, a.fixture_repo = a.anton, a.fixture
    a.mixed, a.skip_browser, a.sample_mtime, a.repeats = False, True, False, 4
    assert platform.system() == "Darwin" and platform.machine() == "arm64"
    device = bench.output("/bin/df", "-P", a.scratch).splitlines()[-1].split()[0]
    assert "APFS" in bench.output("/usr/sbin/diskutil", "info", device)
    git = shutil.which("git", path=a.path)
    assert git
    digest = {name: bench.sha(getattr(a, name)) for name in SHA256}
    assert digest == SHA256
    bundle_digest = bench.sha(a.fixture_bundle) if a.fixture_bundle else None
    assert bundle_digest is None or bundle_digest == FIXTURE_BUNDLE
    tree = bench.output(git, "-C", a.fixture_repo, "rev-parse", "HEAD^{tree}")
    head = bench.output(git, "-C", a.fixture_repo, "rev-parse", "HEAD")
    assert tree == FIXTURE_TREE and bench.manifest(a.fixture_repo) == FIXTURE_MANIFEST
    paths = [a.fixture_repo / value for value in bench.output(
        git, "-C", a.fixture_repo, "ls-files", "-z").split("\0") if value]
    assert len(paths) == FILES and all(path.is_file() and not path.is_symlink() for path in paths)
    assert sum(path.stat().st_size for path in paths) == BYTES
    versions = {key: bench.output(getattr(a, key), "--version") for key in ("t3", "anton")}
    assert versions == {"t3": "t3 v0.1.14-nightly.20261128.5413", "anton": "strata-worktrees 0.2.0-rc.4"}
    orders = [("stock", "builtin", "anton"), ("anton", "builtin", "stock")]
    result = dict(status="RUNNING", host_architecture=platform.machine(),
                  macos=bench.output("/usr/bin/sw_vers", "-productVersion"), filesystem="APFS",
                  host_logical_cpus=os.cpu_count(), t3_commit=T3_COMMIT, anton_commit=ANTON_COMMIT,
                  sha256=digest, versions=versions, node=bench.output(a.node, "--version"),
                  git=bench.output(git, "--version"), fixture_tree=tree, fixture_head=head,
                  fixture_bundle_sha256=bundle_digest, fixture_manifest=FIXTURE_MANIFEST,
                  fixture_regular_files=FILES, fixture_bytes=BYTES, orders=orders, trials=[])

    def save():
        tmp = a.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2) + "\n")
        tmp.replace(a.output)

    save()
    for block, order in enumerate(orders, 1):
        for position, arm in enumerate(order, 1):
            with tempfile.TemporaryDirectory(prefix=f"block{block}-{arm}-", dir=a.scratch) as folder:
                started_load = os.getloadavg()
                row = bench.trial(a, Path(folder), arm, None)
                validate(row, arm, head)
                row["edit_control"] = check_edit(git, Path(folder), a.path)
                row.update(profile="fresh isolated profile", block=block, position=position,
                           loadavg_start=started_load, loadavg_end=os.getloadavg())
                result["trials"].append(row)
                save()
                print(block, arm, "creates", len(row["creates"]), flush=True)
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
