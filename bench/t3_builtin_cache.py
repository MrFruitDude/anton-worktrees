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
from contextlib import contextmanager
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

    mount = base / "apfs"
    mount.mkdir()
    for attempt in range(3):
        image = base / f"trial-{attempt}.sparseimage"
        try:
            output(
                "hdiutil",
                "create",
                "-size",
                "2g",
                "-fs",
                "APFS",
                "-type",
                "SPARSE",
                "-volname",
                f"CacheTrial-{base.name[-8:]}",
                image,
            )
            break
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            time.sleep(1)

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
        output(git, "clone", "--no-local", "--quiet", a.fixture_repo, repo, env=env)
    else:
        fixture(repo, 128, 65536, a.path)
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
    head = output(git, "-C", repo, "rev-parse", "HEAD", env=env)
    tree_id = output(git, "-C", repo, "rev-parse", "HEAD^{tree}", env=env)
    digest = manifest(repo)
    paths = [
        Path(p)
        for p in output(git, "-C", repo, "ls-files", "-z", env=env).split("\0")
        if p and not (repo / p).is_symlink() and (repo / p).is_file()
    ]
    variants = {"main": {"head": head, "checksum": digest, "changed": []}}
    refs = ["main"] * getattr(a, "repeats", 4)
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

    def rpc(tag, payload):
        req = {"port": server_port, "token": token, "tag": tag, "payload": payload}
        response = json.loads(
            output(a.node, BENCH / "rpc.mjs", input=json.dumps(req), env=env)
        )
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
    with service(command, root / "create.log", repo, env) as proc:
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
            branch = f"bench-{i}"
            parent = profile / "worktrees" / "fixture"
            present = set(parent.iterdir()) if parent.exists() else set()
            before = published()
            hit0 = hits()
            start = time.monotonic_ns()
            response = rpc(
                "vcs.createWorktree",
                {"cwd": str(repo), "refName": ref, "newRefName": branch, "path": None},
            )
            finish = time.monotonic_ns()
            path = Path(response["worktree"]["path"]).resolve(strict=True)
            assert path.parent == parent and path not in present
            trees.append(path)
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
            snap = storage(repo, trees, cache, after, paths) if MAC else None
            mtime_samples = []
            if getattr(a, "sample_mtime", False) and MAC and after:
                for rel in paths[:8]:
                    source_file = repo / rel
                    worktree_file = path / rel
                    payload_file = after[0] / rel
                    source_ns = source_file.lstat().st_mtime_ns
                    worktree_ns = worktree_file.lstat().st_mtime_ns
                    payload_ns = payload_file.lstat().st_mtime_ns
                    mtime_samples.append(
                        {
                            "path": str(rel),
                            "source_mtime_ns": source_ns,
                            "worktree_mtime_ns": worktree_ns,
                            "payload_mtime_ns": payload_ns,
                            "matches_payload": worktree_ns == payload_ns,
                            "matches_source": worktree_ns == source_ns,
                        }
                    )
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
                    "cache_wait_after_status_ms": warm_ms,
                    "ms": (finish - start) / 1e6,
                    "seed_hits": hits() - hit0,
                    "cache_published_before": bool(before),
                    "cache_published_after": bool(after),
                    "storage": snap,
                    **({"mtime_samples": mtime_samples} if getattr(a, "sample_mtime", False) else {}),
                    "status": status,
                    "checksum": variants[ref]["checksum"],
                }
            )
        db = profile / "userdata" / "statev2.sqlite"
        assert db.is_file()
    final_volume = capacity() if capacity else None
    warm = []
    cold = []
    if MAC and not capacity and not getattr(a, "skip_browser", False):
        insert_transcripts(db, trees[:4], 80)
        with service(command, root / "browser.log", repo, env) as proc:
            wait(url + "/.well-known/t3/environment", proc)
            pairing = json.loads(cli("pairing", "create", "--json"))
            cold, warm = browser(a, root, env, url, pairing["credential"], a.rounds)
            assert all(
                r["href"].split("?")[0].endswith(f"/fixture-{r['thread']}")
                for r in cold + warm
            )
    if arm == "anton":
        output(a.rust, "clear-seeds", env=env)
    return {
        "arm": arm,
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
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("t3", "rust", "scratch", "output"):
        p.add_argument("--" + flag, type=Path, required=True)
    for flag in ("node", "path", "chromium", "chromedriver", "anton-head"):
        p.add_argument("--" + flag, required=True)
    p.add_argument("--mixed", action="store_true")
    p.add_argument("--private-volume", action="store_true")
    p.add_argument("--fixture-repo", type=Path)
    p.add_argument("--blocks", type=int, choices=(1, 3, 6), default=6)
    a = p.parse_args()
    a.scratch = a.scratch.resolve(strict=True)
    a.rust = a.rust.resolve(strict=True)
    a.messages = 80
    a.rounds = 16
    if MAC:
        fs = output(
            "diskutil",
            "info",
            output("df", "-P", a.scratch).splitlines()[-1].split()[0],
        )
        assert "apfs" in fs.lower()
    else:
        assert output("findmnt", "-n", "-o", "FSTYPE", "-T", a.scratch) == "btrfs"
    arms = ("stock", "builtin", "anton")
    orders = list(itertools.permutations(arms))
    random.Random(16351).shuffle(orders)
    if a.blocks == 3:
        orders = [arms, arms[1:] + arms[:1], arms[2:] + arms[:2]]
    orders = orders[: a.blocks] if MAC else [("builtin",)]
    files = [
        *sorted(BENCH.parent.glob("src/**/*.rs")),
        BENCH.parent / "Cargo.toml",
        BENCH.parent / "Cargo.lock",
    ]
    source_manifest = {str(f.relative_to(BENCH.parent)): sha(f) for f in files}
    result = {
        "anton_source_sha256": hashlib.sha256(
            json.dumps(source_manifest, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "anton_source_manifest": source_manifest,
        "upstream_tag": "v0.1.14-nightly.20261127.5345",
        "upstream_commit": "4c72563d949f4aa022c7b10e5c2fea3464e17a9d",
        "chromium": output(a.chromium, "--version"),
        "chromedriver": output(a.chromedriver, "--version"),
        "mixed": a.mixed,
        "private_volume": a.private_volume,
        "status": "RUNNING",
        "platform": platform.system(),
        "filesystem": "APFS" if MAC else "Btrfs",
        "kernel": platform.release(),
        "machine": platform.machine(),
        "host": platform.node(),
        "anton_head": a.anton_head,
        "anton_version": output(a.rust, "--version"),
        "binaries_sha256": {
            "t3": sha(a.t3),
            "anton": sha(a.rust),
            "runner": sha(__file__),
        },
        "git": output(shutil.which("git", path=a.path), "--version"),
        "orders": orders,
        "trials": [],
    }

    def save():
        tmp = a.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2) + "\n")
        tmp.replace(a.output)

    save()
    for i, order in enumerate(orders):
        for pos, arm in enumerate(order):
            with tempfile.TemporaryDirectory(
                prefix=f"builtin-{i + 1}-{arm}-", dir=a.scratch
            ) as d:
                try:
                    with trial_volume(Path(d), a.private_volume) as (root, capacity):
                        row = trial(a, root, arm, capacity)
                except Exception as exc:
                    result.update(
                        status="FAILED",
                        failed={
                            "block": i + 1,
                            "arm": arm,
                            "error": type(exc).__name__,
                        },
                    )
                    save()
                    raise
                row.update(block=i + 1, position=pos + 1)
                result["trials"].append(row)
                save()
                print(
                    i + 1,
                    arm,
                    [
                        r["storage"]["cache_payload_shared_by_checkout"][-1]
                        if r["storage"]
                        else None
                        for r in row["creates"]
                    ],
                    flush=True,
                )
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
