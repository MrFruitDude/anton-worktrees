"""Measure existing T3 thread navigation in isolated Linux Chromium."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import signal
import socket
import sqlite3
import statistics
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from t3_rpc import fixture

BENCH = Path(__file__).resolve().parent


def http(url, data=None, method=None):
    request = urllib.request.Request(
        url, data=None if data is None else json.dumps(data).encode(),
        headers={"Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(request, timeout=35) as response:
        return json.load(response)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait(url, process):
    for _ in range(200):
        if process.poll() is not None:
            raise RuntimeError(f"Exited: {process.args[0]}")
        try:
            return http(url)
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Startup timed out: {url}")


@contextmanager
def service(command, log_path, cwd, env):
    with log_path.open("wb") as log:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            yield process
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=10)


def prepare(root, arm, env):
    repo = root / "fixture"
    fixture(repo, 128, 65536, env["PATH"])
    trees = []
    for index in range(4):
        tree = root / f"tree-{index}"
        subprocess.run(["git", "-C", repo, "worktree", "add", "-qb",
                        f"bench-{index}", tree], env=env, check=True)
        if arm == "shared":
            for source in sorted(repo.glob("d*/f*")):
                target = tree / source.relative_to(repo)
                subprocess.run(["cp", "--reflink=always", "--remove-destination",
                                "-p", source, target], check=True)
        trees.append(tree)
    evidence = subprocess.check_output(
        ["filefrag", "-v", *[str(tree / "d0/f0") for tree in [repo, *trees]]], text=True)
    count = sum(",shared," in line for line in evidence.splitlines())
    assert count == (5 if arm == "shared" else 0), evidence
    return repo, trees, evidence


def browser(args, root, env, url, token, rounds):
    driver = f"http://127.0.0.1:{port()}"
    with service([args.chromedriver, "--port=" + driver.rsplit(":", 1)[1]],
                 root / "chromedriver.log", root, env) as process:
        wait(driver + "/status", process)
        session = http(driver + "/session", {"capabilities": {"alwaysMatch": {
            "goog:chromeOptions": {"binary": args.chromium, "args": [
                "--headless", "--no-sandbox", "--no-first-run", "--disable-background-networking",
                "--disable-sync", "--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                "--user-data-dir=" + str(root / "chromium")]}}}})["value"]["sessionId"]
        endpoint = driver + "/session/" + session
        try:
            try:
                http(endpoint + "/url", {"url": url + "/pair#token=" + token})
            except urllib.error.HTTPError as error:
                raise RuntimeError(json.load(error)["value"]["message"].replace(token, "[pairing]")) from None
            http(endpoint + "/timeouts", {"script": 25000})
            samples = []
            for index in range(rounds + 4):
                thread = index % 4
                result = http(endpoint + "/execute/async", {
                    "script": (BENCH / "thread_open.js").read_text(),
                    "args": [f"Synthetic thread {thread}", marker(thread, args.messages - 1)],
                })["value"]
                if "ms" not in result:
                    raise RuntimeError(result)
                samples.append({"thread": thread, "ms": result["ms"], "href": result["href"]})
            return samples[:4], samples[4:]
        finally:
            http(endpoint, method="DELETE")


def marker(thread, index):
    return f"Fixture transcript {thread} message {index:04d}"


def trial(args, root, arm):
    root.mkdir()
    home = root / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
           "DO_NOT_TRACK": "1", "GIT_CONFIG_NOSYSTEM": "1"}
    env.update({name: str(root / name.lower()) for name in
                ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")})
    maintenance = []
    creates = []
    trace = root / "seed.log.trace"
    if args.rust:
        env.update(PATH=args.path, STRATA_HOME=str(root / "strata"),
                   STRATA_TRACE=str(trace), SHELL="/bin/zsh", ZDOTDIR=str(home))
        repo = root / "fixture"
        fixture(repo, 128, 65536, env["PATH"])
        if arm == "rust":
            shim = root / "shim"
            shim.mkdir()
            (shim / "git").symlink_to(args.rust)
            env["PATH"] = str(shim) + os.pathsep + env["PATH"]
            subprocess.run([args.rust, "register", repo], env=env, check=True,
                           stdout=subprocess.DEVNULL)
            if os.uname().sysname == "Darwin":
                warm = subprocess.check_output([args.rust, "warm"], env=env, text=True)
                assert json.loads(warm)["warm"], warm
        (home / ".zprofile").write_text("export PATH=" + shlex.quote(env["PATH"]) + "\n")
    else:
        repo, trees, evidence = prepare(root, arm, env)
    profile = root / "profile"
    listen = port()
    url = f"http://127.0.0.1:{listen}"
    command = [args.t3, "--host", "127.0.0.1", "--port", str(listen),
               "--base-dir", profile, "--no-browser",
               "--auto-bootstrap-project-from-cwd", "--log-level", "error"]

    def cli(*params):
        return subprocess.check_output([args.t3, "auth", *params, "--base-dir", profile],
                                       env=env, text=True).strip()

    with service(command, root / "seed.log", repo, env) as process:
        version = wait(url + "/.well-known/t3/environment", process)["serverVersion"]
        db, = profile.rglob("statev2.sqlite")
        if args.rust:
            token = cli("session", "issue", "--scope", "source-control:write",
                        "--scope", "filesystem:read", "--ttl", "15m", "--token-only")
            trees = []
            head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], env=env)
            for index in range(4):
                started = time.perf_counter()
                response = json.loads(subprocess.check_output(
                    [args.node, BENCH / "rpc.mjs"], text=True, env=env,
                    input=json.dumps(dict(port=listen, token=token, tag="vcs.createWorktree",
                        payload=dict(cwd=str(repo), refName="main", newRefName=f"bench-{index}",
                                     path=None)))))
                creates.append(1000 * (time.perf_counter() - started))
                assert response["_tag"] == "Success", response
                tree = Path(response["value"]["worktree"]["path"]).resolve()
                assert profile.resolve() in tree.parents
                trees.append(tree)
            if arm == "rust":
                for phase in ("first", "repeat"):
                    started = time.perf_counter()
                    lines = subprocess.check_output([args.rust, "maintain"], env=env, text=True)
                    maintenance.append(dict(phase=phase, ms=1000 * (time.perf_counter() - started),
                                            output=[json.loads(line) for line in lines.splitlines()]))
            for index, tree in enumerate(trees):
                def git(*params):
                    return subprocess.check_output(["git", "-C", tree, *params], env=env)
                assert git("branch", "--show-current").strip() == f"bench-{index}".encode()
                assert git("rev-parse", "HEAD") == head
                assert not git("status", "--porcelain")
                for source in repo.glob("d*/f*"):
                    assert source.read_bytes() == (tree / source.relative_to(repo)).read_bytes()
                assert os.readlink(tree / "link") == os.readlink(repo / "link")
            evidence = None
            if os.uname().sysname == "Linux":
                extent_paths = [str(tree / "d0/f0") for tree in [repo, *trees]]
                evidence = subprocess.check_output(["filefrag", "-v", *extent_paths], text=True)
                evidence = evidence.replace(str(root), "<fixture>")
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
            for sequence in range(args.messages):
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
    started = time.perf_counter()
    with service(command, root / "measure.log", repo, env) as process:
        wait(url + "/.well-known/t3/environment", process)
        startup_ms = 1000 * (time.perf_counter() - started)
        pairing = json.loads(cli("pairing", "create", "--json"))
        warmup, samples = browser(args, root, env, url, pairing["credential"], args.rounds)
    for row in warmup + samples:
        assert row["href"].split("?", 1)[0].endswith(f"/fixture-{row['thread']}"), row
    durations = sorted(row["ms"] for row in samples)
    seed_hits = trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0
    shared_extents = sum(",shared," in line for line in (evidence or "").splitlines())
    return dict(arm=arm, version=version, extent_evidence=evidence, warmup=warmup,
                startup_ms=startup_ms, create_ms=creates, maintenance=maintenance,
                seed_hits=seed_hits, shared_extent_rows=shared_extents,
                checkout_parity=bool(args.rust),
                samples=samples, median_ms=statistics.median(durations),
                p95_ms=durations[math.ceil(len(durations) * .95) - 1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--t3", required=True)
    parser.add_argument("--chromium", default="/usr/bin/chromium")
    parser.add_argument("--rust", type=Path)
    parser.add_argument("--chromedriver", default="chromedriver")
    parser.add_argument("--node", default="/usr/bin/node")
    parser.add_argument("--path", default="/usr/bin:/bin")
    parser.add_argument("--scratch", type=Path, default=BENCH)
    parser.add_argument("--rounds", default=40, type=int)
    parser.add_argument("--messages", default=80, type=int)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 4 or args.rounds % 4 or not 1 <= args.messages <= 3600:
        parser.error("rounds must be a positive multiple of four and messages must be 1–3600")
    result = dict(rounds=args.rounds, messages_per_thread=args.messages,
                  kernel=os.uname().release, chromium=subprocess.check_output(
                      [args.chromium, "--version"], text=True).strip(), trials=[])
    if args.rust:
        args.rust = args.rust.resolve(strict=True)
        result["binary_sha256"] = {
            "rust": hashlib.file_digest(args.rust.open("rb"), "sha256").hexdigest(),
            "t3": hashlib.file_digest(open(args.t3, "rb"), "sha256").hexdigest(),
        }
        result["source_sha256"] = {
            str(path.relative_to(BENCH.parent)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted([*BENCH.parent.glob("src/**/*.rs"), *BENCH.parent.glob("Cargo.*"),
                                BENCH / "thread_open.py", BENCH / "thread_open.js",
                                BENCH / "rpc.mjs", BENCH / "t3_rpc.py"])
        }
    managed = "rust" if args.rust else "shared"
    with tempfile.TemporaryDirectory(prefix=".thread-open-", dir=args.scratch) as directory:
        for number, arm in enumerate(("stock", managed, managed, "stock")):
            measured = trial(args, Path(directory) / f"{number}-{arm}", arm)
            result["trials"].append(measured)
            args.output.write_text(json.dumps(result, indent=2) + "\n")
            print(arm, measured["median_ms"], measured["p95_ms"], flush=True)


if __name__ == "__main__":
    main()
