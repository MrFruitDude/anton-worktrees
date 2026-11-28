"""Matched T3 page-sharing holdout. Run on a Mac with the two companion bench dirs on PYTHONPATH."""

import argparse
import contextlib
import gc
import hashlib
import json
import os
import platform
import plistlib
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from pages import Probe, change, clean_env
from t3_page import stable_streams
from thread_open_holdout import browser, insert_transcripts, port, service, wait

from bench import GIT, Image, capacity, compare, fixture, git, manifest, require, run

HERE = Path(__file__).resolve().parent
clock = time.monotonic_ns


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def checksum(data):
    return hashlib.sha256(data).hexdigest()


class PrivateImage(Image):
    def detach(self):
        if self.attached:
            for attempt in range(8):
                images = plistlib.loads(run("hdiutil", "info", "-plist"))["images"]
                own = [
                    i
                    for i in images
                    if Path(i["image-path"]).resolve() == self.path.resolve()
                ]
                if not own:
                    break
                device = own[0]["system-entities"][0]["dev-entry"]
                # After syncing, a private image can still have a stale opener.
                # Re-resolve this image before each eject. Record a forced eject.
                command = ["hdiutil", "detach", "-quiet", device]
                if attempt == 7:
                    command = ["diskutil", "eject", "force", device]
                    self.force_count = getattr(self, "force_count", 0) + 1
                if not subprocess.run(
                    command, check=False, capture_output=True
                ).returncode:
                    break
                time.sleep(0.4)
            else:
                raise RuntimeError(f"could not detach {self.path}")
            self.attached = False


@contextlib.contextmanager
def connection(args, env, port_number, token):
    with subprocess.Popen(
        [args.node, HERE / "connection.mjs"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    ) as proc:

        def send(data):
            proc.stdin.write(json.dumps(data) + "\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())

        try:
            hello = send({"port": port_number, "token": token})
            require(hello["ready"], "no persistent socket")

            def rpc(tag, payload):
                result = send({"tag": tag, "payload": payload})
                reply = result["exit"]
                require(
                    reply["_tag"] == "Success", f"{tag} failed: {reply.get('cause')}"
                )
                return result["id"], result["wall_ms"], reply["value"]

            yield rpc, hello["pid"]
        finally:
            proc.stdin.close()
            if proc.wait(timeout=5):
                raise RuntimeError("persistent transport exited with error")


def allocation_breakdown(root):
    """File accounting only. APFS container counters remain the authoritative allocation."""
    groups = {}
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        parts = path.relative_to(root).parts
        group = "/".join(parts[:2]) if parts[0] == "profile" else parts[0]
        stat = path.stat()
        entry = groups.setdefault(
            group,
            {"files": 0, "logical": 0, "file_blocks_with_shared_counted_per_file": 0},
        )
        entry["files"] += 1
        entry["logical"] += stat.st_size
        entry["file_blocks_with_shared_counted_per_file"] += stat.st_blocks * 512
    return groups


def verify(root, area, origin, revs, trees, env):
    area.mkdir()
    os.chown(area, -1, root.stat().st_gid)
    controls = area / "repo"
    run(GIT, "clone", "-q", "--no-local", origin, controls, env=env)
    records = []
    for i, rev in enumerate(revs):
        oracle = area / f"native-{i}"
        git(controls, "worktree", "add", "--detach", oracle, rev, env=env)
        expected = manifest(oracle)
        stage = git(oracle, "ls-files", "--stage", "-z", env=env)
        for j in range(3):
            wt = trees[3 * i + j]
            compare(manifest(wt), expected, "clean native manifest")
            require(
                git(wt, "ls-files", "--stage", "-z", env=env) == stage, "clean index"
            )
            require(
                git(wt, "rev-parse", "HEAD", env=env).decode().strip() == rev, "HEAD"
            )
            for tree in (wt, oracle):
                f = tree / "same-size"
                info = f.stat()
                with f.open("r+b") as h:
                    byte = h.read(1)[0]
                    h.seek(0)
                    h.write(bytes([byte ^ (j + 1)]))
                os.utime(f, ns=(info.st_atime_ns, info.st_mtime_ns))
                (tree / "stage-me").write_text(f"staged {i}/{j}\n")
                git(tree, "add", "--", "stage-me", env=env)
            row = {
                "clean_manifest_sha256": checksum(
                    repr(sorted(expected.items())).encode()
                ),
                "clean_stage_sha256": checksum(stage),
            }
            for label, cmd in [
                ("dirty_status", ("status", "--porcelain=v1", "-z")),
                ("index_stage", ("ls-files", "--stage", "-z")),
                ("unstaged_diff", ("diff", "--binary")),
                ("staged_diff", ("diff", "--cached", "--binary")),
            ]:
                value = git(wt, *cmd, env=env)
                require(value == git(oracle, *cmd, env=env), label)
                require(value, "missing dirty comparison")
                row[label + "_sha256"] = checksum(value)
                if label == "dirty_status":
                    require(
                        set(value.split(b"\0"))
                        == {b" M same-size", b"M  stage-me", b""},
                        "status paths",
                    )
            records.append(row)
            git(oracle, "reset", "--hard", "-q", rev, env=env)
    return records


def trial(a, base, origin, revs, arm, smoke):
    image = PrivateImage(base)
    image.attach()
    try:
        root = image.mount
        (root / ".metadata_never_index").touch()
        (root / ".fseventsd").mkdir(exist_ok=True)
        (root / ".fseventsd/no_log").touch()
        caps = {"empty": image.sample()}
        home, repo, state, profile = (
            base / "home",
            root / "repo",
            root / "state",
            root / "profile",
        )
        home.mkdir()
        env = clean_env(home)
        env.update(
            STRATA_HOME=str(state),
            STRATA_TRACE=str(base / "hits"),
            T3CODE_HOME=str(profile),
            ZDOTDIR=str(home),
            SHELL="/bin/zsh",
            DO_NOT_TRACK="1",
        )
        for n in ("CONFIG", "DATA", "STATE", "CACHE"):
            env["XDG_" + n + "_HOME"] = str(home / n.lower())
        run(GIT, "clone", "-q", "--no-local", origin, repo, env=env)
        for i, ref in enumerate(revs):
            git(repo, "branch", f"bench-ref-{i}", ref, env=env)
        caps["source"] = image.sample()
        probe = Probe()
        probe.control(root)
        shim = base / "bin"
        shim.mkdir()
        is_page = arm == "page"
        (shim / "git").symlink_to(a.product if is_page else GIT)
        env["PATH"] = str(shim) + ":" + env["PATH"]
        (home / ".zprofile").write_text(
            "export PATH=" + shlex.quote(env["PATH"]) + "\n"
        )
        n = port()
        url = f"http://127.0.0.1:{n}"
        command = [
            a.t3,
            "--host",
            "127.0.0.1",
            "--port",
            str(n),
            "--base-dir",
            profile,
            "--no-browser",
            "--auto-bootstrap-project-from-cwd",
            "--log-level",
            "error",
        ]

        def cli(*args):
            return (
                run(a.t3, "auth", *args, "--base-dir", profile, env=env)
                .decode()
                .strip()
            )

        common = (repo / ".git").resolve()
        outer = state / "seeds" / checksum(os.fsencode(common))

        def seeds():
            if is_page:
                return sorted(outer.glob("rust-v1/*/*/tree"))
            return sorted(
                p.parent / "files"
                for p in (profile / "caches/worktree-checkouts").glob("*/*/directories")
                if (p.parent / "index").is_file()
            )

        def hits():
            f = base / "hits"
            return f.read_text().splitlines().count("seed-hit") if f.exists() else 0

        rows, prep, trees = [], [], []
        with service(command, base / "create.log", repo, env) as server:
            descriptor = wait(url + "/.well-known/t3/environment", server)
            require(
                descriptor["capabilities"].get("fastWorktreeCheckout") is True,
                "missing capability",
            )
            token = cli(
                "session",
                "issue",
                *(
                    v
                    for s in (
                        "source-control:write",
                        "filesystem:read",
                        "orchestration:read",
                        "settings:write",
                    )
                    for v in ("--scope", s)
                ),
                "--ttl",
                "15m",
                "--token-only",
            )
            with connection(a, env, n, token) as (rpc, pid):
                enabled = not is_page
                require(
                    rpc("server.getSettings", {})[2]["fastWorktreeCheckout"] is False,
                    "fresh settings",
                )
                rpc(
                    "server.updateSettings",
                    {"patch": {"fastWorktreeCheckout": enabled}},
                )
                require(
                    rpc("server.getSettings", {})[2]["fastWorktreeCheckout"] is enabled,
                    "setting readback",
                )
                require(not seeds(), "initial cache")
                print(
                    "preflight",
                    arm,
                    "APFS allocation",
                    capacity(root),
                    "single socket PID",
                    pid,
                    flush=True,
                )
                io_start = probe.counters(root)
                t0 = clock()
                registration = None
                if is_page:
                    run(a.product, "register", repo, env=env)
                    registration = (clock() - t0) / 1e6
                caps["profile_ready_live"] = capacity(root)
                for i, rev in enumerate(revs[:1] if smoke else revs):
                    for j in range(2 if smoke else 3):
                        parent = profile / "worktrees" / "repo"
                        present = set(parent.iterdir()) if parent.exists() else set()
                        branch = f"bench-{i}" if j == 1 else f"trial-{i}-{j}"
                        was = hits()
                        start = clock()
                        ident, js_ms, response = rpc(
                            "vcs.createWorktree",
                            {
                                "cwd": str(repo),
                                "refName": f"bench-ref-{i}",
                                "newRefName": branch,
                                "path": None,
                            },
                        )
                        finish = clock()
                        require(
                            0 < js_ms <= (finish - start) / 1e6 + 0.01,
                            "monotonic timing mismatch",
                        )
                        wt = Path(response["worktree"]["path"]).resolve(strict=True)
                        require(
                            wt.parent == parent and wt not in present, "fresh target"
                        )
                        trees.append(wt)
                        ss = clock()
                        require(
                            git(
                                wt,
                                "status",
                                "--porcelain=v1",
                                "--untracked-files=all",
                                env=env,
                            )
                            == b"",
                            "dirty first status",
                        )
                        se = clock()
                        require(
                            git(wt, "branch", "--show-current", env=env)
                            .decode()
                            .strip()
                            == branch,
                            "branch",
                        )
                        hit = hits() - was
                        if is_page:
                            require(
                                hit == int(j > 0),
                                f"shim hit mismatch {i}/{j}: {hit}, requests={list(outer.glob('*'))}",
                            )
                        rows.append(
                            {
                                "revision": i,
                                "repeat": j,
                                "branch": branch,
                                "sha": rev,
                                "id": ident,
                                "rpc_ms": js_ms,
                                "controller_ns": [start, finish],
                                "first_status_ns": [ss, se],
                                "first_status_clean": True,
                                "shim_hits": hit,
                                "cache_entries_at_return": len(seeds()),
                            }
                        )
                        if j == 0 and (is_page or i == 0):
                            startprep = clock()
                            prior = set(seeds())
                            if is_page:
                                request = json.loads(
                                    (outer / "requested.json").read_text()
                                )
                                require(
                                    Path(request["git"]).samefile(GIT),
                                    "Git executable mismatch",
                                )
                                # Use the exact executable recorded by the release shim on this miss.
                                warm_env = dict(
                                    env, QUALIFY_NATIVE_TIMES="1", QUALIFY_PAGES="1"
                                )
                                if i:
                                    warm_env["QUALIFY_BASE_COMMIT"] = revs[i - 1]
                                output = (
                                    run(
                                        a.qualify,
                                        "adjacent" if i else "exact",
                                        request["git"],
                                        repo,
                                        outer,
                                        rev,
                                        env=warm_env,
                                    )
                                    .decode()
                                    .strip()
                                )
                                require(
                                    len(set(seeds()) - prior) == 1, "seed publication"
                                )
                                if i:
                                    require(
                                        "page_files=2" in output,
                                        "no verified page patch: " + output,
                                    )
                            else:
                                request, output = None, None
                                deadline = time.monotonic() + 30
                                while not seeds() and time.monotonic() < deadline:
                                    time.sleep(0.01)
                                require(len(seeds()) == 1, "native cache publication")
                            endprep = clock()
                            prep.append(
                                {
                                    "revision": i,
                                    "start_ns": startprep,
                                    "end_ns": endprep,
                                    "from_response_ms": (endprep - finish) / 1e6,
                                    "kind": ("page" if i else "exact")
                                    if is_page
                                    else "async-cache-observed",
                                    "selected_git": request,
                                    "donor": (revs[i - 1] if is_page and i else None),
                                    "output": output,
                                    "bundles": [p.parent.name for p in seeds()],
                                }
                            )
                t1 = clock()
                io_end = probe.counters(root)
                caps["after_rpc_live"] = capacity(root)
        caps["after_create"] = image.sample()
        sources = seeds()
        cache_ids = [stable_streams(p) for p in sources]
        for row, wt in zip(rows, trees):
            ids = stable_streams(wt)
            row["unchanged_clone_ids"] = ids
            shared = sum(
                any(group[k] == val for group in cache_ids) for k, val in enumerate(ids)
            )
            row["shared_unchanged_of_32"] = shared
            expect = 32 if (row["repeat"] > 0 if is_page else wt != trees[0]) else 0
            require(
                shared == expect, f"cache sharing mismatch {shared}, expected {expect}"
            )
        result = {
            "arm": arm,
            "t3_version": descriptor["serverVersion"],
            "native_capability": True,
            "enabled": enabled,
            "connection_pid": pid,
            "socket_count": 1,
            "native_git": GIT,
            "native_git_sha256": hashlib.sha256(Path(GIT).read_bytes()).hexdigest(),
            "registration_ms": registration,
            "creates": rows,
            "prepares": prep,
            "create_prepare_checks_elapsed_ms": (t1 - t0) / 1e6,
            "io_control": probe.control_data,
            "create_prepare_status_io": probe.delta(io_start, io_end),
            "capacity": caps,
            "cache_asset_clone_ids": cache_ids,
            "host_load_end_create": os.getloadavg(),
        }
        if not smoke:
            result["changed_file_sharing_warm_trees"] = probe.sharing(trees[1::3], root)
            result["changed_file_union_bytes"] = probe.unique_payload(
                [repo, *sources, *trees]
            )
            verification_start = clock()
            result["dirty_checks"] = verify(
                root, base / "oracle", origin, revs, trees, env
            )
            result["dirty_verification_ms"] = (clock() - verification_start) / 1e6
            caps["after_edits"] = image.sample()
            result["after_edits_file_groups"] = allocation_breakdown(root)
            # Four real writable trees, one per revision, on matching bench-0..3 branches.
            insert_transcripts(profile / "userdata" / "statev2.sqlite", trees[1::3], 80)
            with service(command, base / "browser.log", repo, env) as server:
                wait(url + "/.well-known/t3/environment", server)
                token = json.loads(cli("pairing", "create", "--json"))["credential"]
                cold, warm = browser(a, base, env, url, token, 16)
                require(
                    all(
                        row["href"].split("?")[0].endswith(f"/fixture-{row['thread']}")
                        for row in cold + warm
                    ),
                    "browser route",
                )
            result.update(browser_first=cold, browser_warm=warm)
            # insert_transcripts uses a sqlite3 context manager to commit. Collect
            # the connection before attempting to remount its underlying volume.
            gc.collect()
            caps["after_browser"] = image.sample()
        if is_page:
            run(a.product, "clear-seeds", env=env)
        result["forced_remounts"] = getattr(image, "force_count", 0)
        return result
    finally:
        image.detach()


def main():
    p = argparse.ArgumentParser()
    for k in (
        "t3",
        "qualify",
        "product",
        "node",
        "chromedriver",
        "chromium",
        "output",
        "scratch",
    ):
        p.add_argument("--" + k, required=True, type=Path)
    p.add_argument("--smoke", action="store_true")
    a = p.parse_args()
    for k in vars(a).copy():
        if isinstance(getattr(a, k), Path):
            setattr(a, k, getattr(a, k).resolve())
    a.chromium = str(a.chromium)
    a.messages = 80
    os.umask(0o022)
    require(not a.output.exists(), "output already exists")
    record = {
        "status": "RUNNING",
        "host": platform.node(),
        "os": platform.platform(),
        "git": run(GIT, "--version").decode().strip(),
        "input_sha256": {
            k: sha(getattr(a, k))
            for k in ("t3", "qualify", "product", "node", "chromedriver")
        },
        "runner_sha256": sha(__file__),
        "rpc_runner_sha256": sha(HERE / "connection.mjs"),
        "trials": [],
    }

    def save():
        temp = a.output.with_suffix(".tmp")
        temp.write_text(json.dumps(record, indent=2) + "\n")
        temp.replace(a.output)

    save()
    with tempfile.TemporaryDirectory(dir=a.scratch) as d:
        base = Path(d).resolve()
        origin = base / "origin"
        h = base / "fixture-home"
        h.mkdir()
        revs = fixture(origin, clean_env(h), change)
        require(
            revs
            == [
                "3cf8a869dfa008b130543049942d9273f9f1b28c",
                "8cdb7cda55b3c2a4ed28e03180eca71f508054d4",
                "e455d582301fed5f149f7bbee8afe12529adb9c2",
                "227bb7138df7791c72b3238136b6cdbc78df570d",
            ],
            "prior open corpus differs",
        )
        record["refs"] = revs
        for n, order in enumerate(
            [("builtin", "page")]
            if a.smoke
            else [("builtin", "page"), ("page", "builtin")],
            1,
        ):
            for arm in order:
                before = os.getloadavg()
                print("starting", n, arm, before, flush=True)
                with tempfile.TemporaryDirectory(dir=base) as s:
                    one = trial(a, Path(s), origin, revs, arm, a.smoke)
                record["trials"].append(dict(pair=n, load_start=before, **one))
                save()
                print("finished", n, arm, flush=True)
    record["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
