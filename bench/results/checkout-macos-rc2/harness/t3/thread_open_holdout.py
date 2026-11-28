"""Paired packaged T3 holdout on a native APFS or Btrfs scratch directory."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import random
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import time

from thread_open import BENCH, browser, marker, port, service, wait
from t3_rpc import fixture


def output(*command, **kwargs):
    return subprocess.check_output(command, text=True, **kwargs).strip()


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest(repo):
    digest = hashlib.sha256()
    files = subprocess.check_output(["git", "-C", repo, "ls-files", "-z"],
                                    env={"HOME": str(repo), "PATH": "/usr/bin:/bin",
                                         "GIT_CONFIG_NOSYSTEM": "1"}).split(b"\0")[:-1]
    for raw in sorted(files):
        path = repo / os.fsdecode(raw)
        if path.is_symlink():
            mode, data = "120000", os.fsencode(os.readlink(path))
        else:
            mode = "100755" if path.stat().st_mode & 0o111 else "100644"
            data = path.read_bytes()
        digest.update(mode.encode() + b" " + raw + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def insert_transcripts(db, trees, messages):
    with sqlite3.connect(db) as connection:
        template, = connection.execute(
            "SELECT payload_json FROM orchestration_v2_projection_threads").fetchone()
        for index, tree in enumerate(trees):
            thread_id = f"fixture-{index}"
            thread = json.loads(template)
            thread.update(id=thread_id, title=f"Synthetic thread {index}",
                          branch=f"bench-{index}", worktreePath=str(tree))
            thread["lineage"]["rootThreadId"] = thread_id
            connection.execute(
                "INSERT INTO orchestration_v2_projection_threads "
                "(thread_id, project_id, title, default_provider, runtime_mode, "
                "interaction_mode, created_at, updated_at, payload_json, provider_instance_id) "
                "VALUES (?, ?, ?, 'codex', 'full-access', 'default', ?, ?, ?, 'codex')",
                (thread_id, thread["projectId"], thread["title"],
                 thread["createdAt"], thread["updatedAt"], json.dumps(thread)))
            for sequence in range(messages):
                timestamp = thread["updatedAt"]
                message_id = f"{thread_id}-{sequence}"
                role = "assistant" if sequence % 2 else "user"
                message = dict(id=message_id, threadId=thread_id, runId=None, nodeId=None,
                               role=role, text=marker(index, sequence), attachments=[],
                               streaming=False, createdBy="user" if role == "user" else "agent",
                               creationSource="web", createdAt=timestamp, updatedAt=timestamp)
                connection.execute(
                    "INSERT INTO orchestration_v2_projection_messages "
                    "(message_id, thread_id, role, streaming, created_at, updated_at, payload_json) "
                    "VALUES (?, ?, ?, 0, ?, ?, ?)",
                    (message_id, thread_id, role, timestamp, timestamp, json.dumps(message)))
                item_type = role + "_message"
                item = dict(id="item-" + message_id, threadId=thread_id, runId=None,
                            nodeId=None, providerThreadId=None, providerTurnId=None,
                            nativeItemRef=None, parentItemId=None, ordinal=sequence,
                            status="completed", title=None, startedAt=timestamp,
                            completedAt=timestamp, updatedAt=timestamp, type=item_type,
                            messageId=message_id, text=message["text"], attachments=[],
                            streaming=False, createdBy="user", creationSource="web",
                            inputIntent="turn_start")
                connection.execute(
                    "INSERT INTO orchestration_v2_projection_turn_items "
                    "(turn_item_id, thread_id, ordinal, type, status, updated_at, payload_json) "
                    "VALUES (?, ?, ?, ?, 'completed', ?, ?)",
                    (item["id"], thread_id, sequence, item_type, timestamp, json.dumps(item)))


def trial(args, root, arm):
    linux = platform.system() == "Linux"
    home, repo, profile = (root / name for name in ("home", "fixture", "profile"))
    home.mkdir()
    trace = root / "seed.trace"
    env = dict(HOME=str(home), PATH=args.path, LANG="C.UTF-8", DO_NOT_TRACK="1",
               GIT_CONFIG_NOSYSTEM="1", T3CODE_HOME=str(profile), STRATA_HOME=str(root / "state"),
               STRATA_TRACE=str(trace), SHELL="/bin/zsh", ZDOTDIR=str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env[name] = str(root / name.lower())
    fixture(repo, 128, 65536, args.path)
    git = shutil.which("git", path=args.path)
    # Pin the fixture's commit as well as its content across both hosts and arms.
    date = "2026-01-01T00:00:00Z"
    output(git, "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=bench@example.invalid",
           "commit", "--amend", "--no-edit", "--date", date, env={**env, "GIT_COMMITTER_DATE": date})
    head = output(git, "-C", repo, "rev-parse", "HEAD", env=env)
    checksum = manifest(repo)
    if arm == "candidate":
        output(args.rust, "register", repo, env=env)
        if not linux:
            assert json.loads(output(args.rust, "warm", env=env))["warm"]
            shim = root / "shim"
            shim.mkdir()
            (shim / "git").symlink_to(args.rust)
            env["PATH"] = str(shim) + ":" + args.path
    (home / ".zprofile").write_text("export PATH=" + shlex.quote(env["PATH"]) + "\n")
    listen = port()
    url = f"http://127.0.0.1:{listen}"
    server = [args.t3, "--host", "127.0.0.1", "--port", str(listen), "--base-dir", profile,
              "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]

    def cli(*params):
        return output(args.t3, "auth", *params, "--base-dir", profile, env=env)

    def hits():
        return trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0

    trees, creates, maintenance = [], [], []
    with service(server, root / "create.log", repo, env) as process:
        version = wait(url + "/.well-known/t3/environment", process)["serverVersion"]
        db, = profile.rglob("statev2.sqlite")
        token = cli("session", "issue", "--scope", "source-control:write", "--scope",
                    "filesystem:read", "--ttl", "15m", "--token-only")
        parent = profile / "worktrees" / "fixture"
        assert not parent.exists()
        for i in range(4):
            branch = f"bench-{i}"
            had_parent = parent.exists()
            existing = set(parent.iterdir()) if had_parent else set()
            request = dict(port=listen, token=token, tag="vcs.createWorktree", payload=dict(
                cwd=str(repo), refName="main", newRefName=branch, path=None))
            before = hits()
            start = time.monotonic_ns()
            response = json.loads(output(args.node, BENCH / "rpc.mjs", input=json.dumps(request), env=env))
            end = time.monotonic_ns()
            assert response["_tag"] == "Success", response["_tag"]
            tree = Path(response["value"]["worktree"]["path"]).resolve(strict=True)
            assert tree.parent == parent and tree not in existing
            creates.append(dict(ms=(end-start)/1e6, start_ns=start, end_ns=end, branch=branch,
                                directory=str(tree.relative_to(profile)), target_was_absent=True,
                                parent_was_absent=not had_parent, seed_hits=hits()-before))
            trees.append(tree)
        if linux and arm == "candidate":
            for i in range(12):
                start = time.monotonic_ns()
                rows = [json.loads(line) for line in output(args.rust, "maintain", env=env).splitlines()]
                end = time.monotonic_ns()
                assert rows and all(row.get("status") in ("complete", "limited", "idle") for row in rows), rows
                active = any(row["files_checked"] or row["reindexed_worktrees"] or row["limited"] for row in rows)
                maintenance.append(dict(ms=(end-start)/1e6, start_ns=start, end_ns=end, active=active, output=rows))
                if not active:
                    break
            assert not maintenance[-1]["active"]
        extent = None
        if linux:
            extent = output("filefrag", "-v", *[p / "d0/f0" for p in [repo, *trees]]).replace(str(root), "<trial>")
        for tree, row in zip(trees, creates):
            branch = output(git, "-C", tree, "branch", "--show-current", env=env)
            commit = output(git, "-C", tree, "rev-parse", "HEAD", env=env)
            status = output(git, "-C", tree, "status", "--porcelain=v1", "--untracked-files=all", env=env)
            contents = manifest(tree)
            assert (branch, commit, status, contents) == (row["branch"], head, "", checksum)
            row.update(head=commit, git_status=status, checkout_sha256=contents)
    insert_transcripts(db, trees, args.messages)
    started = time.monotonic_ns()
    with service(server, root / "browser.log", repo, env) as process:
        wait(url + "/.well-known/t3/environment", process)
        startup_ms = (time.monotonic_ns()-started)/1e6
        pairing = json.loads(cli("pairing", "create", "--json"))
        browser_started = time.monotonic_ns()
        cold, warm = browser(args, root, env, url, pairing["credential"], args.rounds)
        for row in cold + warm:
            assert row["href"].split("?", 1)[0].endswith(f"/fixture-{row['thread']}")
    accepted = sum(row["bytes_accepted"] for entry in maintenance for row in entry["output"])
    shared = sum(",shared," in line for line in (extent or "").splitlines())
    product = (accepted > 0 and shared >= 2 if linux else hits() == len(creates))
    return dict(arm=arm, profile_id=root.name, version=version, creates=creates,
                git=git, path=env["PATH"].replace(str(root), "<trial>"), startup_ms=startup_ms,
                cold=cold, warm=warm, browser_started_ns=browser_started, maintenance=maintenance,
                seed_hits=hits(), extent_evidence=extent, accepted_bytes=accepted,
                product_verified=product if arm == "candidate" else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "rust", "chromium", "chromedriver", "node", "scratch", "output", "metadata"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--path", required=True)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    args.rounds, args.messages = 40, 80
    args.chromium = str(args.chromium)
    args.scratch = args.scratch.resolve(strict=True)
    meta = json.loads(args.metadata.read_text())
    for name, digest in (meta["source_manifest"] | meta["runner_dependencies"]).items():
        assert sha(BENCH.parent / name) == digest, name
    linux = platform.system() == "Linux"
    filesystem = (output("findmnt", "-n", "-o", "FSTYPE", "-T", args.scratch) if linux
                  else plistlib.loads(subprocess.check_output(["diskutil", "info", "-plist",
                           output("df", "-P", args.scratch).splitlines()[-1].split()[0]]))["FilesystemType"])
    assert filesystem == ("btrfs" if linux else "apfs"), filesystem
    orders = [("stock", "candidate"), ("candidate", "stock")]*2
    random.Random(args.seed).shuffle(orders)
    result = dict(source=meta, host=platform.node(), system=platform.system(), kernel=platform.release(),
                  machine=platform.machine(), filesystem=filesystem, git=output(shutil.which("git", path=args.path), "--version"),
                  rustc=output(Path.home()/".cargo/bin/rustc", "-Vv"), candidate_version=output(args.rust, "--version"),
                  chromium=output(args.chromium, "--version"), driver=output(args.chromedriver, "--version"),
                  binaries_sha256={k:sha(getattr(args,k)) for k in ("rust","t3","chromedriver","node")},
                  runner_sha256=sha(__file__), seed=args.seed, orders=orders, rounds=args.rounds,
                  messages_per_thread=args.messages, trials=[], status="RUNNING")
    def save():
        tmp = args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2) + "\n")
        tmp.replace(args.output)
    save()
    for i, arms in enumerate(orders):
        for j, arm in enumerate(arms):
            with tempfile.TemporaryDirectory(prefix=f"holdout-{i+1}-{j+1}-{arm}-", dir=args.scratch) as directory:
                root = Path(directory)
                try:
                    row = trial(args, root, arm)
                    row.update(pair=i+1, position=j+1)
                    result["trials"].append(row)
                    save()
                    print(i+1, j+1, arm, row["seed_hits"], row["accepted_bytes"], flush=True)
                except Exception as exc:
                    result.update(status="FAILED", failed_trial=dict(pair=i+1, position=j+1, arm=arm, error=type(exc).__name__))
                    save()
                    raise
                finally:
                    if (root / "state").is_dir():
                        output(args.rust, "clear-seeds", env=dict(HOME=str(root / "home"), STRATA_HOME=str(root / "state"), PATH=args.path))
    result["status"] = "PASS" if all(t["product_verified"] is not False for t in result["trials"]) else "PRODUCT_PATH_FAILED"
    save()


if __name__ == "__main__":
    main()
