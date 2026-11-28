"""Compare three packaged T3 checkout routes with independent disposable profiles."""

import argparse
import ctypes
import hashlib
import itertools
import json
import os
import platform
import plistlib
import random
import shlex
import shutil
import struct
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from persistent import connection
from pathlib import Path

from thread_open_holdout import (
    BENCH,
    browser,
    fixture,
    insert_transcripts,
    manifest,
    output,
    port,
    service,
    sha,
    wait,
)

LIBC = ctypes.CDLL(None, use_errno=True)
ATTRIBUTES = struct.pack("=HHIIIII", 5, 0, 0x80000000, 0, 0, 0, 0x1108)
MAC = platform.system() == "Darwin"


def apfs_stream(path):
    """APFS ATTR_CMNEXT_PRIVATESIZE, CLONEID and CLONE_REFCNT, with returned bitmap."""
    buf = ctypes.create_string_buffer(128)
    if LIBC.getattrlist(os.fsencode(path), ATTRIBUTES, buf, len(buf), 0x20):
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), str(path))
    size, _, _, _, _, bitmap, private, clone, refs = struct.unpack_from(
        "=IIIIIIqQI", buf.raw
    )
    assert size == 44 and bitmap == 0x1108 and clone > 0, str(path)
    assert refs >= 1 or path.stat().st_size == 0, str(path)
    return clone, path.stat().st_blocks * 512, private, refs


def storage(repo, trees, cache, payload, paths):
    groups = {}
    for label, root in [("source", repo), *[(str(i), p) for i, p in enumerate(trees)]]:
        groups[label] = {p: apfs_stream(root / p) for p in paths}
    payload_rows = [{p: apfs_stream(root / p)[0] for p in paths} for root in payload]
    cache_rows = [
        apfs_stream(f) for f in cache.rglob("*") if not f.is_symlink() and f.is_file()
    ]
    streams = {}
    for row in [*cache_rows, *(r for group in groups.values() for r in group.values())]:
        clone, allocated, _, _ = row
        assert streams.setdefault(clone, allocated) == allocated
    sharing = [
        sum(
            any(group[p] == groups[str(i)][p][0] for group in payload_rows)
            for p in paths
        )
        for i in range(len(trees))
    ]
    return {
        "cache_regular_files": len(cache_rows),
        "cache_allocated_bytes": sum(r[1] for r in cache_rows),
        "cache_private_file_bytes": sum(r[2] for r in cache_rows),
        "cache_payload_shared_by_checkout": sharing,
        "unique_file_data_bytes": sum(streams.values()),
        "tracked_regular_files": len(paths),
    }


@contextmanager
def trial_volume(base, isolated):
    if not isolated:
        yield base, None
        return
    from footprint_mac import attach, image_capacity

    image = base / "trial.sparseimage"
    mount = base / "apfs"
    mount.mkdir()
    output(
        "hdiutil",
        "create",
        "-quiet",
        "-size",
        "2g",
        "-fs",
        "APFS",
        "-type",
        "SPARSE",
        "-volname",
        "CacheTrial",
        image,
    )

    def detach_image():
        # Unmount can succeed while eject fails, leaving no mount point to retry.
        # Resolve only this disposable image's backing device on each attempt.
        last = None
        for _ in range(20):
            images = plistlib.loads(
                subprocess.check_output(["hdiutil", "info", "-plist"])
            )["images"]
            match = [
                row
                for row in images
                if Path(row["image-path"]).resolve() == image.resolve()
            ]
            if not match:
                return
            device = match[0]["system-entities"][0]["dev-entry"]
            last = subprocess.run(
                ["hdiutil", "detach", device], check=False, capture_output=True
            )
            if last.returncode == 0:
                return
            time.sleep(0.5)
        last.check_returncode()

    attach(image, mount)
    (mount / ".metadata_never_index").touch()
    try:

        def settled():
            detach_image()
            attach(image, mount)
            return image_capacity(mount)

        yield mount, settled
    finally:
        detach_image()


def trial(a, root, arm, capacity):
    repo, home, profile, state = [
        root / name for name in ("fixture", "home", "profile", "anton")
    ]
    empty_volume = capacity() if capacity else None
    if capacity:
        # Measure repository, real checkout caches and linked trees on this disk.
        # Keep independent T3 SQL/WAL, logs and the user directory on the host disk.
        control = root.parent / "control"
        control.mkdir()
        home = control / "home"
        profile.mkdir()
        userdata = control / "userdata"
        userdata.mkdir()
        (profile / "userdata").symlink_to(userdata, target_is_directory=True)
    home.mkdir()
    env = {
        "HOME": str(home),
        "PATH": a.path,
        "LANG": "C.UTF-8",
        "DO_NOT_TRACK": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "T3CODE_HOME": str(profile),
        "STRATA_HOME": str(state),
        "STRATA_TRACE": str(root / "trace"),
        "SHELL": "/bin/zsh",
        "ZDOTDIR": str(home),
    }
    env.update(
        {
            n: str(root / n.lower())
            for n in (
                "XDG_CONFIG_HOME",
                "XDG_DATA_HOME",
                "XDG_CACHE_HOME",
                "XDG_STATE_HOME",
            )
        }
    )
    git = shutil.which("git", path=a.path)
    if a.fixture_repo:
        output(git, "clone", "--branch", "main", "--no-local", "--quiet", a.fixture_repo, repo, env=env)
    else:
        fixture(repo, 128, 131072, a.path)
        date = "2026-01-01T00:00:00Z"
        output(
            git,
            "-C",
            repo,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=bench@example.invalid",
            "commit",
            "--amend",
            "--no-edit",
            "--date",
            date,
            env={**env, "GIT_COMMITTER_DATE": date},
        )
    if arm == "anton":
        output(a.rust, "register", repo, env=env)
        shim = root / "shim"
        shim.mkdir()
        (shim / "git").symlink_to(a.rust)
        env["PATH"] = str(shim) + ":" + a.path
    (home / ".zprofile").write_text("export PATH=" + shlex.quote(env["PATH"]) + "\n")
    trace_file=root/"git.trace2"
    if getattr(a, "profile_git", False):
        output(git, "config", "--file", home/".gitconfig", "trace2.eventTarget", str(trace_file), env=env)
    head = output(git, "-C", repo, "rev-parse", "HEAD", env=env)
    tree_id = output(git, "-C", repo, "rev-parse", "HEAD^{tree}", env=env)
    digest = manifest(repo)
    paths = [
        Path(p)
        for p in output(git, "-C", repo, "ls-files", "-z", env=env).split("\0")
        if p and not (repo / p).is_symlink() and (repo / p).is_file()
    ]
    variants = {"main": {"head": head, "checksum": digest, "changed": []}}
    refs = ["main"] * 4
    if a.mixed:
        nonempty = [p for p in paths if (repo / p).stat().st_size]
        for number, name in enumerate(("sibling-b", "sibling-c")):
            output(git, "-C", repo, "switch", "-q", "-c", name, "main", env=env)
            # Four disjoint, same-length edits per sibling, keeping all paths identical.
            changed = nonempty[number * 4 : number * 4 + 4]
            assert len(changed) == 4
            for rel in changed:
                with (repo / rel).open("r+b") as f:
                    byte = f.read(1)
                    f.seek(0)
                    f.write(bytes([byte[0] ^ 1]))
            date = "2026-01-02T00:00:00Z"
            output(
                git,
                "-C",
                repo,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=bench@example.invalid",
                "commit",
                "-qam",
                name,
                env={**env, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
            )
            variants[name] = {
                "head": output(git, "-C", repo, "rev-parse", "HEAD", env=env),
                "checksum": manifest(repo),
                "changed": list(map(str, changed)),
            }
            refs += [name, name]
        output(git, "-C", repo, "switch", "-q", "main", env=env)
    before_volume = capacity() if capacity else None
    server_port = port()
    url = f"http://127.0.0.1:{server_port}"
    command = [
        a.t3,
        "--host",
        "127.0.0.1",
        "--port",
        str(server_port),
        "--base-dir",
        profile,
        "--no-browser",
        "--auto-bootstrap-project-from-cwd",
        "--log-level",
        "error",
    ]

    def cli(*params):
        return output(a.t3, "auth", *params, "--base-dir", profile, env=env)

    rpc_timings = {}
    env["FAST_T3_PHASES"] = str(root / "t3-phases")
    if getattr(a,"fault",False):
        env["FAST_T3_FAULT"] = str(root/"fault-proof.jsonl")
    connected = None
    def rpc(tag, payload):
        req = {"port": server_port, "token": token, "tag": tag, "payload": payload}
        response = connected(tag, payload) if connected else json.loads(
            output(a.node, BENCH / "rpc.mjs", input=json.dumps(req), env=env)
        )
        rpc_timings[tag] = response.get("labTiming")
        if response["_tag"] != "Success":
            raise RuntimeError(
                f"{tag} returned {response['_tag']}: {str(response.get('cause', ''))[:280]}"
            )
        return response["value"]

    cache = (
        state / "seeds" if arm == "anton" else profile / "caches" / "worktree-checkouts"
    )

    def published():
        if arm == "anton":
            return sorted(
                f.parent / "tree"
                for f in cache.rglob("index.sha256")
                if (f.parent / "tree").is_dir() and len(f.parent.name) == 64
            )
        return [
            f.parent / "files"
            for f in cache.glob("*/*/directories")
            if (f.parent / "index").is_file() and len(f.parent.name) == 57
        ]

    def hits():
        trace = root / "trace"
        return trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0

    rows = []
    trees = []
    warm_output = None
    readiness_ms = None
    with service(command, root / "create.log", repo, env) as proc, ExitStack() as clients:
        descriptor = wait(url + "/.well-known/t3/environment", proc)
        scopes = (
            "source-control:write",
            "filesystem:read",
            "orchestration:read",
            "settings:write",
        )
        token = cli(
            "session",
            "issue",
            *(v for s in scopes for v in ("--scope", s)),
            "--ttl",
            "15m",
            "--token-only",
        )
        if getattr(a, "persistent", False):
            connected = clients.enter_context(connection(a.node, env, server_port, token))
        default = rpc("server.getSettings", {})["fastWorktreeCheckout"]
        assert default is False
        enabled = arm == "builtin"
        if enabled:
            assert (
                rpc("server.updateSettings", {"patch": {"fastWorktreeCheckout": True}})[
                    "fastWorktreeCheckout"
                ]
                is True
            )
        actual = rpc("server.getSettings", {})["fastWorktreeCheckout"]
        assert actual is enabled
        cap = descriptor["capabilities"].get("fastWorktreeCheckout")
        assert (cap is True) == MAC and not published()
        for i, ref in enumerate(refs):
            if getattr(a, "phase_sample", None) and i in (0, 1):
                a.phase_sample(i, proc.pid)
            branch = f"bench-{i}"
            parent = profile / "worktrees" / "fixture"
            present = set(parent.iterdir()) if parent.exists() else set()
            before = published()
            hit0 = hits()
            trace_before = trace_file.stat().st_size if trace_file.exists() else 0
            start = time.monotonic_ns()
            response = rpc(
                "vcs.createWorktree",
                {"cwd": str(repo), "refName": ref, "newRefName": branch, "path": None},
            )
            finish = time.monotonic_ns()
            git_processes=[]
            if trace_file.exists():
                with trace_file.open("rb") as f:
                    f.seek(trace_before)
                    for line in f:
                        event=json.loads(line)
                        if event["event"] in ("start","exit","child_start","child_exit"):
                            git_processes.append(event)
            path = Path(response["worktree"]["path"]).resolve(strict=True)
            assert path.parent == parent and path not in present
            trees.append(path)
            if getattr(a, "after_probe", None):
                a.after_probe(i, path)
            status_start = time.monotonic_ns()
            status = output(
                git,
                "-C",
                path,
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
                env=env,
            )
            status_ms = (time.monotonic_ns() - status_start) / 1e6
            second_status_ms = None
            if getattr(a, "persistent", False):
                second = time.monotonic_ns()
                assert not output(git, "-C", path, "status", "--porcelain=v1", "--untracked-files=all", env=env)
                second_status_ms = (time.monotonic_ns() - second) / 1e6
            warm_ms = None
            if MAC and ((i == 0 and enabled) or (i in (0, 4, 6) and arm == "anton")):
                warm_start = time.monotonic_ns()
                if arm == "anton":
                    warm_output = [
                        json.loads(s)
                        for s in output(a.rust, "warm", env=env).splitlines()
                    ]
                deadline = time.monotonic() + 30
                while len(published()) <= len(before) and time.monotonic() < deadline:
                    time.sleep(0.02)
                warm_ms = (time.monotonic_ns() - warm_start) / 1e6
                if i == 0:
                    readiness_ms = (time.monotonic_ns() - finish) / 1e6
            after = published()
            sample = getattr(a, "cache_sample_paths", None) or paths[:8]
            shared = sum(any(apfs_stream(tree / p)[0] == apfs_stream(path / p)[0] for tree in after) for p in sample)
            snap = dict(sampled=len(sample), shared=shared)
            if getattr(a, "cache_sample_paths", None):
                snap["identities"] = [dict(path=str(p), source_clone_id=apfs_stream(repo / p)[0],
                    worktree_clone_id=apfs_stream(path / p)[0], cache_clone_ids=[apfs_stream(tree / p)[0] for tree in after]) for p in sample]
            if i>0 and getattr(a,"fault",False):
                assert shared==0, "expected full native fallback"
            elif i>0 and arm in ("builtin","anton"):
                assert shared==len(sample), (arm, shared, len(sample))
            if arm=="anton":
                assert hits()-hit0 == (0 if i==0 else 1)
            assert (
                not status
                and output(git, "-C", path, "branch", "--show-current", env=env)
                == branch
            )
            assert (
                output(git, "-C", path, "rev-parse", "HEAD", env=env)
                == variants[ref]["head"]
                and manifest(path) == variants[ref]["checksum"]
            )
            rows.append(
                {
                    "index": i,
                    "ref": ref,
                    "branch": branch,
                    "cache_entries": len(after),
                    "first_status_ms": status_ms,
                    "second_status_ms": second_status_ms,
                    "cache_wait_after_status_ms": warm_ms,
                    "ms": (finish - start) / 1e6,
                    "rpc_timing": rpc_timings["vcs.createWorktree"],
                    "git_processes":git_processes,
                    "seed_hits": hits() - hit0,
                    "cache_published_before": bool(before),
                    "cache_published_after": bool(after),
                    "storage": snap,
                    "status": status,
                    "checksum": variants[ref]["checksum"],
                }
            )
        if getattr(a, "phase_sample", None):
            a.phase_sample("end", proc.pid)
        userdata = profile / "userdata"
        database_root = userdata if userdata.is_symlink() else profile
        (db,) = database_root.rglob("statev2.sqlite")
    final_volume = capacity() if capacity else None
    warm = []
    cold = []
    if getattr(a, "browser_trial", None):
        cold, warm = a.browser_trial(command, env, url, repo, profile, db, trees)
    if arm == "anton":
        output(a.rust, "clear-seeds", env=env)
    return {
        "arm": arm,
        "fault_events": (root/"fault-proof.jsonl").read_text().splitlines() if getattr(a,"fault",False) else [],
        "phase_marks": [json.loads(row) for row in (root/"t3-phases").read_text().splitlines()] if (root/"t3-phases").exists() else [],
        "profile": root.name,
        "default_setting": default,
        "readback_setting": actual,
        "server_fast_checkout_capability": cap,
        "t3_version": descriptor["serverVersion"],
        "head": head,
        "fixture_tree": tree_id,
        "fixture_sha256": digest,
        "regular_files": len(paths),
        "creates": rows,
        "after_first_response_to_cache_observed_ms": readiness_ms,
        "warm_command_output": warm_output,
        "variants": variants,
        "whole_volume": {
            "empty": empty_volume,
            "before_server": before_volume,
            "after_checkouts_and_caches": final_volume,
        }
        if capacity
        else None,
        "warm": warm,
        "cold": cold,
    }


def main():
    import sys
    from types import SimpleNamespace
    from statistics import median
    base, t3, rc1, candidate, workload, bundle = sys.argv[1:]
    base = Path(base).resolve()
    root = base / ("rpc-" + workload)
    root.mkdir(mode=0o700,exist_ok=True)
    bins = {"rc1":Path(rc1).resolve(), "candidate":Path(candidate).resolve()}
    a=SimpleNamespace(t3=t3,node="/opt/homebrew/bin/node",path="/opt/homebrew/bin:/usr/bin:/bin",
                      fixture_repo=None if bundle=="-" else bundle, mixed=False)
    labels=("stock","builtin","rc1","candidate")
    # Four-treatment Williams design balances position and first-order carryover.
    orders=[(0,1,3,2),(1,2,0,3),(2,3,1,0),(3,0,2,1)]
    result=dict(workload=workload, host=platform.node(), t3_sha256=sha(t3),
                git=output("/opt/homebrew/bin/git","--version"), builds={k:sha(p) for k,p in bins.items()},
                samples=[])
    out=base/("rpc-"+workload+".json")
    if out.exists(): result=json.loads(out.read_text())
    for i,order in enumerate(orders,1):
        for pos,index in enumerate(order,1):
            arm=labels[index]
            if any(r["block"]==i and r["arm"]==arm for r in result["samples"]): continue
            a.rust=bins.get(arm)
            with tempfile.TemporaryDirectory(dir=root, ignore_cleanup_errors=True) as d:
                row=trial(a,Path(d),"anton" if arm in bins else arm,None)
            row.update(arm=arm,block=i,position=pos)
            result["samples"].append(row)
            out.write_text(json.dumps(result,indent=2)+"\n")
            print(workload,i,arm,round(median(r["ms"] for r in row["creates"][1:]),1),flush=True)


if __name__=="__main__":
    main()
