"""Exercise official Linux T3 in single-use native Btrfs profiles."""

import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

BENCH = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(BENCH), str(BENCH / "results/checkout-macos-rc2/harness/t3")]
from persistent import connection
from thread_open import browser, port, service, wait
from thread_open_holdout import fixture, insert_transcripts, manifest, output, sha


def extent(path):
    request = bytearray(32 + 56 * 64)
    struct.pack_into("=QQIIII", request, 0, 0, (1 << 64) - 1, 1, 0, 64, 0)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME), "rb") as handle:
        fcntl.ioctl(handle, 0xC020660B, request)
    count, = struct.unpack_from("=I", request, 20)
    assert 0 < count < 64
    return [struct.unpack_from("=QQQ16xI", request, 32 + 56 * i) for i in range(count)]


def cache_sample(profile):
    cache = profile / "caches/worktree-checkouts"
    return {"directory_present": cache.exists(),
            "entries": sum(1 for _ in cache.rglob("*")),
            "published": sum((path.parent / "index").is_file() for path in cache.rglob("directories"))}


def trial(root, t3, preview):
    home, repo, profile = (root / name for name in ("home", "fixture", "profile"))
    home.mkdir()
    env = dict(HOME=str(home), PATH="/usr/bin:/bin", LANG="C.UTF-8", SHELL="/bin/bash",
               DO_NOT_TRACK="1", GIT_CONFIG_NOSYSTEM="1", T3CODE_HOME=str(profile),
               STRATA_HOME=str(root / "state"))
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env[key] = str(root / key.lower())
    fixture(repo, 64, 32768, env["PATH"])
    trace = root / "git-trace.jsonl"
    output("git", "config", "--file", home / ".gitconfig", "trace2.eventTarget", str(trace), env=env)

    def git(directory, *args):
        return output("/usr/bin/git", "-C", directory, *args, env=env)

    date = "2026-01-01T00:00:00Z"
    commit_git = ["/usr/bin/git", "-C", repo, "-c", "user.name=Fixture",
                  "-c", "user.email=fixture@example.invalid", "commit"]
    commit_env = env | {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    output(*commit_git, "--amend", "--no-edit", "--date", date, env=commit_env)
    git(repo, "switch", "-qc", "divergent")
    with (repo / "d0/f0").open("r+b") as handle:
        initial = handle.read(1)
        handle.seek(0)
        handle.write(bytes([initial[0] ^ 1]))
    output(*commit_git, "-qam", "Divergent fixture", env=commit_env)
    expected = {"divergent": (git(repo, "rev-parse", "HEAD"), manifest(repo))}
    git(repo, "switch", "-q", "main")
    expected["main"] = (git(repo, "rev-parse", "HEAD"), manifest(repo))
    if preview:
        output(preview, "register", repo, env=env)

    listen = port()
    url = f"http://127.0.0.1:{listen}"
    command = [t3, "--host", "127.0.0.1", "--port", str(listen), "--base-dir", profile,
               "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]

    def cli(*args):
        return output(t3, "auth", *args, "--base-dir", profile, env=env)

    def auth():
        return cli("session", "issue", *(arg for scope in
                   ("source-control:write", "filesystem:read", "orchestration:read", "settings:write")
                   for arg in ("--scope", scope)), "--ttl", "15m", "--token-only")

    def rpc(call, name, payload):
        result = call(name, payload)
        if result["_tag"] != "Success":
            raise RuntimeError(f"{name} returned {result['_tag']}")
        return result["value"]

    report = {"fixture_source_logical_bytes": 64 * 32768, "creates": [], "cache": [],
              "maintenance": []}
    trees = []
    with service(command, root / "create.log", repo, env) as proc, ExitStack() as clients:
        descriptor = wait(url + "/.well-known/t3/environment", proc)
        call = clients.enter_context(connection("/usr/bin/node", env, listen, auth()))
        report["server_version"] = descriptor["serverVersion"]
        report["capability_present"] = "fastWorktreeCheckout" in descriptor["capabilities"]
        report["fast_worktree_capability"] = descriptor["capabilities"].get("fastWorktreeCheckout")
        report["setting_default"] = rpc(call, "server.getSettings", {})["fastWorktreeCheckout"]
        report["setting_set_true"] = rpc(call, "server.updateSettings", {"patch": {"fastWorktreeCheckout": True}})["fastWorktreeCheckout"]
        report["setting_readback_true"] = rpc(call, "server.getSettings", {})["fastWorktreeCheckout"]
        assert report["setting_default"] is False
        assert report["setting_set_true"] is report["setting_readback_true"] is True
        report["cache"].append(cache_sample(profile))
        for index, ref in enumerate(("main", "main", "main", "divergent")):
            branch = f"bench-{index}"
            trace_offset = trace.stat().st_size if trace.exists() else 0
            started = time.monotonic_ns()
            result = rpc(call, "vcs.createWorktree", {
                "cwd": str(repo), "refName": ref, "newRefName": branch, "path": None,
            })
            elapsed_ms = (time.monotonic_ns() - started) / 1e6
            tree = Path(result["worktree"]["path"]).resolve(strict=True)
            assert tree.is_relative_to(profile) and tree not in trees
            events = []
            if trace.exists():
                with trace.open("rb") as handle:
                    handle.seek(trace_offset)
                    events = [json.loads(line) for line in handle]
            native_adds = sum(row["event"] == "start" and "worktree" in row["argv"] and "add" in row["argv"]
                              and str(tree) in row["argv"] for row in events)
            head, checksum = expected[ref]
            assert git(tree, "branch", "--show-current") == branch
            assert git(tree, "rev-parse", "HEAD") == head
            assert git(tree, "status", "--porcelain=v1", "--untracked-files=all") == ""
            assert manifest(tree) == checksum
            trees.append(tree)
            report["creates"].append({"ref": ref, "branch": branch, "checksum": checksum,
                                      "head": head, "clean_status": True, "native_git_worktree_add": native_adds,
                                      "rpc_ms": elapsed_ms})
            if index == 0:
                time.sleep(1)
            report["cache"].append(cache_sample(profile))
        if report["fast_worktree_capability"] is not True:
            assert not any(sample["entries"] for sample in report["cache"])
            assert all(row["native_git_worktree_add"] == 1 for row in report["creates"])

        matching = [repo, *trees[:3]]
        before = [extent(p / "d0/f0") for p in matching]
        assert len(set(tuple(row) for row in before)) == len(matching)
        if preview:
            for _ in range(12):
                rows = [json.loads(line) for line in output(preview, "maintain", env=env).splitlines()]
                assert len(rows) == 1 and rows[0]["status"] in {"complete", "limited", "idle"}
                report["maintenance"].extend(rows)
                if rows[0]["status"] == "idle":
                    break
            assert report["maintenance"][-1]["status"] == "idle"
        after = [extent(p / "d0/f0") for p in matching]
        changed = extent(trees[-1] / "d0/f0")
        report["btrfs"] = {
            "sample_independent_before": len(set(tuple(row) for row in before)) == len(matching),
            "sample_shared_after": all(row == after[0] for row in after) and all(e[3] & 0x2000 for e in after[0]),
            "divergent_sample_remained_distinct": changed != after[0],
            "accepted_bytes": sum(row["bytes_accepted"] for row in report["maintenance"]),
        }
        assert report["btrfs"]["sample_shared_after"] == bool(preview)
        assert report["btrfs"]["divergent_sample_remained_distinct"]
        if preview:
            assert report["btrfs"]["accepted_bytes"] == (4 * 64 - 1) * 32768
        for tree, row in zip(trees, report["creates"]):
            assert manifest(tree) == row["checksum"] and git(tree, "status", "--porcelain") == ""
        assert manifest(repo) == expected["main"][1]
        database, = profile.rglob("statev2.sqlite")

    insert_transcripts(database, trees, 12)
    with service(command, root / "browser.log", repo, env) as proc:
        wait(url + "/.well-known/t3/environment", proc)
        with connection("/usr/bin/node", env, listen, auth()) as call:
            report["setting_persisted_after_restart"] = rpc(call, "server.getSettings", {})["fastWorktreeCheckout"]
            assert report["setting_persisted_after_restart"] is True
        pairing = json.loads(cli("pairing", "create", "--json"))
        args = SimpleNamespace(chromedriver="/usr/bin/chromedriver", chromium="/usr/bin/chromium", messages=12)
        cold, warm = browser(args, root, env, url, pairing["credential"], 4)
        assert all(row["href"].split("?", 1)[0].endswith(f"/fixture-{row['thread']}") for row in cold + warm)
        report["thread_open"] = {"synthetic_messages_per_thread": 12, "cold_route_count": len(cold),
                                 "warm_route_count": len(warm), "rendered_markers_and_routes_verified": True,
                                 "cold_ms": [row["ms"] for row in cold], "warm_ms": [row["ms"] for row in warm]}
        with connection("/usr/bin/node", env, listen, auth()) as call:
            report["setting_set_false"] = rpc(call, "server.updateSettings", {"patch": {"fastWorktreeCheckout": False}})["fastWorktreeCheckout"]
            report["setting_readback_false"] = rpc(call, "server.getSettings", {})["fastWorktreeCheckout"]
            assert report["setting_set_false"] is report["setting_readback_false"] is False
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--t3", type=Path, required=True)
    parser.add_argument("--preview", type=Path)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    t3 = args.t3.resolve(strict=True)
    result = {"t3_binary_sha256": sha(t3), "filesystem": output("findmnt", "-T", args.scratch, "-no", "FSTYPE"), "runs": {}}
    assert result["filesystem"] == "btrfs"
    for label, preview in [("stock", None), *([("preview", args.preview.resolve(strict=True))] if args.preview else [])]:
        root = Path(tempfile.mkdtemp(prefix=f"t3-{label}-", dir=args.scratch.resolve()))
        result["runs"][label] = trial(root, t3, preview)
        if preview:
            result["preview_binary_sha256"] = sha(preview)
        args.output.write_text(json.dumps(result, indent=2) + "\n")
        shutil.rmtree(root)
