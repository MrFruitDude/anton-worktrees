"""Same 12 worktrees via packaged T3 on a loopback-only, disposable project/profile."""

import argparse
import sys
import shlex
import hashlib
import struct
import json
import os
import resource
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench import (
    LIB,
    GIT,
    Image,
    capacity,
    compare,
    fixture,
    git,
    manifest,
    require,
    run,
)
from pages import Probe, change, clean_env

RPC = Path(__file__).resolve().parents[1] / "rpc.mjs"


def stable_streams(tree):
    import ctypes

    attrs = struct.pack("=HHIIIII", 5, 0, 0x80000000, 0, 0, 0, 0x1108)
    ids = []
    for n in range(32):
        p = tree / "assets" / f"blob-{n:02}"
        buf = ctypes.create_string_buffer(128)
        require(
            LIB.getattrlist(os.fsencode(p), attrs, buf, len(buf), 0x20) == 0,
            "clone ID lookup",
        )
        length, _, _, _, _, mask, _, clone_id, refs = struct.unpack_from(
            "=IIIIIIqQI", buf.raw
        )
        require(
            length == 44 and mask == 0x1108 and clone_id > 0 and refs >= 1,
            "invalid clone ID",
        )
        ids.append(clone_id)
    return ids


def trial(base, t3, node, qualify, shim_binary, mode):
    mixed = False
    image = Image(base)
    image.attach()
    try:
        root = image.mount
        (root / ".metadata_never_index").touch()
        (root / ".fseventsd").mkdir(exist_ok=True)
        (root / ".fseventsd/no_log").touch()
        empty = image.sample()
        home = base / "home"
        home.mkdir()
        env = clean_env(home)
        env.update(
            PATH="/usr/bin:/bin:/usr/sbin:/sbin",
            HOMEBREW_NO_AUTO_UPDATE="1",
            SHELL="/bin/zsh",
            ZDOTDIR=str(home),
            DO_NOT_TRACK="1",
            T3CODE_HOME=str(root / "profile"),
            XDG_CONFIG_HOME=str(home / "config"),
            XDG_DATA_HOME=str(home / "data"),
            XDG_STATE_HOME=str(home / "state"),
            XDG_CACHE_HOME=str(home / "cache"),
        )
        origin = base / "origin"
        revs = fixture(origin, env, change, mixed=mixed)
        repo = root / "repo"
        run(GIT, "clone", "-q", "--no-local", origin, repo, env=env)
        profile = root / "profile"
        for i, rev in enumerate(revs):
            git(repo, "branch", f"bench-ref-{i}", rev, env=env)
        managed = mode != "native"
        reactive = mode.startswith("cold-")
        kind = mode.removeprefix("cold-")
        per_hit = []
        trace = root / "seed-hits"
        state = root / "anton"
        if managed:
            shim = base / "shim"
            shim.mkdir()
            (shim / "git").symlink_to(shim_binary)
            env.update(
                PATH=str(shim) + ":" + env["PATH"],
                STRATA_HOME=str(state),
                STRATA_TRACE=str(trace),
                QUALIFY_NATIVE_TIMES="1",
            )
            run(shim_binary, "register", repo, env=env)
        (home / ".zprofile").write_text(
            "export PATH=" + shlex.quote(env["PATH"]) + "\n"
        )
        source = image.sample()
        probe = Probe()
        probe.control(root)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        command = [
            t3,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--base-dir",
            profile,
            "--no-browser",
            "--auto-bootstrap-project-from-cwd",
            "--log-level",
            "error",
        ]
        times = []
        warms = []
        first_warm = 0
        trees = []
        with (base / "server.log").open("wb") as log:
            # Only this private process group is signalled.
            initial = resource.getrusage(resource.RUSAGE_CHILDREN)
            proc = subprocess.Popen(
                command,
                cwd=repo,
                env=env,
                stderr=log,
                stdout=log,
                start_new_session=True,
            )
            try:
                for _ in range(200):
                    require(proc.poll() is None, "private server exited")
                    try:
                        descriptor = json.loads(
                            urllib.request.urlopen(
                                f"http://127.0.0.1:{port}/.well-known/t3/environment",
                                timeout=1,
                            ).read()
                        )
                        break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("private server not ready")
                require(
                    descriptor["capabilities"]["fastWorktreeCheckout"], "cache absent"
                )
                scopes = (
                    "source-control:write",
                    "filesystem:read",
                    "orchestration:read",
                    "settings:write",
                )
                token = (
                    run(
                        t3,
                        "auth",
                        "session",
                        "issue",
                        "--base-dir",
                        profile,
                        *(v for s in scopes for v in ("--scope", s)),
                        "--ttl",
                        "10m",
                        "--token-only",
                        env=env,
                    )
                    .decode()
                    .strip()
                )

                def rpc(tag, payload):
                    req = json.dumps(
                        dict(port=port, token=token, tag=tag, payload=payload)
                    ).encode()
                    res = subprocess.run(
                        [node, RPC], input=req, env=env, capture_output=True
                    )
                    require(not res.returncode, "private RPC transport failed")
                    msg = json.loads(res.stdout)
                    require(
                        msg["_tag"] == "Success",
                        f"RPC {tag}: {str(msg.get('cause', ''))[:400]}",
                    )
                    return msg["value"]

                settings = rpc(
                    "server.updateSettings",
                    {"patch": {"fastWorktreeCheckout": not managed}},
                )
                require(
                    settings["fastWorktreeCheckout"] == (not managed), "cache switch"
                )
                require(
                    rpc("server.getSettings", {})["fastWorktreeCheckout"]
                    == (not managed),
                    "readback",
                )
                cache = profile / "caches" / "worktree-checkouts"
                private_cache = (
                    state
                    / "seeds"
                    / hashlib.sha256(os.fsencode(repo / ".git")).hexdigest()
                )

                def files():
                    if managed:
                        return [
                            p.parent / "tree"
                            for p in private_cache.rglob("index.sha256")
                        ]
                    return [
                        p.parent / "files"
                        for p in cache.glob("*/*/directories")
                        if (p.parent / "index").is_file()
                    ]

                before_io = probe.counters(root)
                ready_bytes = capacity(root)
                batch_start = time.perf_counter()

                def build(i, rev):
                    warm_env = dict(env)
                    warm_env[
                        "QUALIFY_PAGES" if kind == "oracle" else "QUALIFY_STREAM"
                    ] = "1"
                    if i:
                        warm_env["QUALIFY_BASE_COMMIT"] = revs[i - 1]
                    t = time.perf_counter()
                    detail = (
                        run(
                            qualify,
                            "adjacent" if i else "exact",
                            GIT,
                            repo,
                            private_cache,
                            rev,
                            env=warm_env,
                        )
                        .decode()
                        .strip()
                    )
                    require(
                        not i
                        or ("page_files=2" if kind == "oracle" else "streamed_files=2")
                        in detail,
                        "unexpected warm path",
                    )
                    warms.append(dict(seconds=time.perf_counter() - t, trace=detail))

                def hit_count():
                    return (
                        trace.read_text().splitlines().count("seed-hit")
                        if trace.exists()
                        else 0
                    )

                for i, rev in enumerate(revs):
                    if managed and not reactive:
                        build(i, rev)
                    for j in range(3):
                        prior_hits = hit_count() if managed else 0
                        start = time.perf_counter()
                        branch = f"trial-{i}-{j}"
                        response = rpc(
                            "vcs.createWorktree",
                            dict(
                                cwd=str(repo),
                                refName=f"bench-ref-{i}",
                                newRefName=branch,
                                path=None,
                            ),
                        )
                        times.append(time.perf_counter() - start)
                        path = Path(response["worktree"]["path"]).resolve()
                        require(
                            path.is_relative_to(root) and path not in trees,
                            "unexpected checkout destination",
                        )
                        trees.append(path)
                        if managed:
                            actual = hit_count() - prior_hits
                            require(
                                actual == int(not reactive or j > 0),
                                f"unexpected RPC hit at revision {i}, checkout {j}: {actual}",
                            )
                            per_hit.append(actual)
                            if reactive and j == 0:
                                build(i, rev)
                        if i == j == 0 and not managed:
                            wait = time.perf_counter()
                            while not files() and time.perf_counter() - wait < 25:
                                time.sleep(0.02)
                            require(files(), "first cache not ready")
                            first_warm = time.perf_counter() - wait
                all_wall = time.perf_counter() - batch_start
                hits = (
                    trace.read_text().splitlines().count("seed-hit")
                    if trace.exists()
                    else 0
                )
                require(
                    not managed or hits == (8 if reactive else 12),
                    f"wrong managed hit total: {hits}",
                )
                paths = files()
                require(paths, "no T3 cache")
                during_io = probe.delta(before_io, probe.counters(root))
                created_live = capacity(root)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(8)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
        final = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = dict(
            user_s=final.ru_utime - initial.ru_utime,
            system_s=final.ru_stime - initial.ru_stime,
            scope="private server lifetime including auth, node RPC clients and counter probes",
        )
        created = image.sample()
        streams = [stable_streams(p) for p in paths]
        shared = [
            sum(
                any(other[k] == item for other in streams)
                for k, item in enumerate(stable_streams(wt))
            )
            for wt in trees
        ]
        sharing = probe.sharing(trees[1::3], root)
        # Same fixture edits as the Rust arms, including all twelve staged entries.
        oracle_area = base / "oracles"
        oracle_area.mkdir()
        os.chown(oracle_area, -1, root.stat().st_gid)
        controls = oracle_area / "repo"
        run(GIT, "clone", "-q", "--no-local", origin, controls, env=env)
        for i, rev in enumerate(revs):
            oracle = oracle_area / f"native-{i}"
            git(controls, "worktree", "add", "--detach", oracle, rev, env=env)
            expected = manifest(oracle)
            idx = git(oracle, "ls-files", "--stage", "-z", env=env)
            for j in range(3):
                wt = trees[3 * i + j]
                compare(manifest(wt), expected, "T3 native clean manifest")
                require(
                    git(wt, "rev-parse", "HEAD", env=env).decode().strip() == rev
                    and git(wt, "ls-files", "--stage", "-z", env=env) == idx,
                    "T3 HEAD/index",
                )
                require(
                    not git(wt, "status", "--porcelain=v1", "-z", env=env),
                    "T3 dirty at creation",
                )
                for tree in [wt, oracle]:
                    f = tree / "same-size"
                    s = f.stat()
                    with f.open("r+b") as h:
                        b = h.read(1)[0]
                        h.seek(0)
                        h.write(bytes([b ^ (j + 1)]))
                    os.utime(f, ns=(s.st_atime_ns, s.st_mtime_ns))
                    (tree / "stage-me").write_text(f"staged {i}/{j}\n")
                    git(tree, "add", "--", "stage-me", env=env)
                for cmd in [
                    ("status", "--porcelain=v1", "-z"),
                    ("ls-files", "--stage", "-z"),
                    ("diff", "--binary"),
                    ("diff", "--cached", "--binary"),
                ]:
                    require(
                        git(wt, *cmd, env=env) == git(oracle, *cmd, env=env),
                        "T3 dirty parity",
                    )
                git(oracle, "reset", "--hard", "-q", rev, env=env)
        return dict(
            mode=mode,
            explicit_warms=warms,
            window_wall_s=all_wall,
            trace_hits=hits,
            hits_by_request=per_hit,
            t3_version=descriptor["serverVersion"],
            t3_sha256=hashlib.sha256(t3.read_bytes()).hexdigest(),
            revisions=revs,
            capacity_bytes=dict(
                empty=empty,
                source=source,
                profile_ready_mounted=ready_bytes,
                after_rpc_mounted=created_live,
                after_create=created,
                after_edits=image.sample(),
            ),
            largest_files_outside_worktrees=[
                dict(path=str(path.relative_to(root)), logical_bytes=size)
                for size, path in sorted(
                    (
                        (f.stat().st_size, f)
                        for f in root.rglob("*")
                        if not f.is_symlink()
                        and f.is_file()
                        and not any(p in f.parents for p in trees)
                    ),
                    reverse=True,
                )[:12]
            ],
            rpc_creation_wall_s=times,
            first_background_warm_wait_s=first_warm,
            cache_entries=len(paths),
            calibrated_write_control=probe.control_data,
            create_plus_background_warm_io=during_io,
            sharing=sharing,
            two_files_unique_physical_bytes=probe.unique_payload(
                [repo, *paths, *trees]
            ),
            measurement_scope="Source, worktrees and complete T3 profile on image. Disposable HOME outside image.",
            verified_worktrees=len(trees),
            unchanged_assets_sharing_cache_out_of_32=shared,
            cpu=cpu,
        )
    finally:
        image.detach()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("t3", type=Path)
    p.add_argument("node", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("qualify", type=Path)
    p.add_argument("shim_binary", type=Path)
    p.add_argument(
        "--order",
        nargs="+",
        choices=["native", "oracle", "stream", "cold-oracle", "cold-stream"],
        default=["native", "oracle", "stream", "stream", "oracle", "native"],
    )
    a = p.parse_args()
    require(not a.output.exists(), "output exists")
    os.umask(0o022)
    rows = []
    for mode in a.order:
        print(f"packaged RPC: {mode}", flush=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="t3-stream-") as tmp:
            rows.append(
                trial(
                    Path(tmp).resolve(),
                    a.t3.resolve(),
                    a.node.resolve(),
                    a.qualify.resolve(),
                    a.shim_binary.resolve(),
                    mode,
                )
            )
            a.output.write_text(json.dumps(dict(arms=rows), indent=2) + "\n")
