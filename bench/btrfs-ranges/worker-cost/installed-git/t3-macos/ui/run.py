#!/usr/bin/env python3
"""Measure destination thread rendering on packaged T3 and native macOS Chrome."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("checkout_matrix", HERE.parent / "run.py")
checkout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checkout)
from thread_open import marker, port, service, wait
from thread_open_holdout import insert_transcripts

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
BROWSER_SCRIPT = next(p for p in (HERE, *HERE.parents) if (p / "t3_large_linux.py").is_file()) / (
    "cargo-outputs/build-once/t3-native-mac/browser/browser.mjs"
)
MESSAGES = 80
ROUNDS = 3


def probe_browser(root, env, url, credential, destinations, chrome=CHROME, node=checkout.NODE, startup_timeout_ms=None):
    chrome_home = root / "chrome"
    flags = [
        chrome, "--headless", "--window-size=1440,1000", "--no-first-run",
        "--disable-background-networking", "--disable-sync", "--no-proxy-server",
        "--use-mock-keychain", "--disable-gpu", "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
        f"--user-data-dir={chrome_home}", "about:blank",
    ]
    with service(flags, root / "chrome.log", root, env) as browser:
        deadline = time.monotonic() + (startup_timeout_ms / 1000 if startup_timeout_ms else 15)
        active = chrome_home / "DevToolsActivePort"
        while not active.exists() and time.monotonic() < deadline and browser.poll() is None:
            time.sleep(.05)
        debug_port = int(active.read_text().splitlines()[0])
        devtools = f"http://127.0.0.1:{debug_port}"
        version = wait(devtools + "/json/version", browser)["Browser"]
        with subprocess.Popen([node, BROWSER_SCRIPT], env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as client:
            def exchange(data):
                client.stdin.write(json.dumps(data) + "\n")
                client.stdin.flush()
                line = client.stdout.readline()
                if not line:
                    raise RuntimeError("CDP client exited before reporting success")
                return json.loads(line)

            rows = []
            try:
                boot = dict(debugPort=debug_port, pairing=url + "/pair#token=" + credential)
                if startup_timeout_ms:
                    boot["startupTimeoutMs"] = startup_timeout_ms
                assert exchange(boot)["ready"]
                for cycle in range(ROUNDS + 1):
                    for n in destinations:
                        row = exchange([n, MESSAGES - 1])
                        assert row["path"].endswith(f"/fixture-{n}") and row["marker"] == marker(n, MESSAGES - 1)
                        assert row["ms"] > 0 and row["end_epoch_ms"] > row["start_epoch_ms"]
                        rows.append(dict(cycle=cycle, thread=n, **row))
            finally:
                client.stdin.close()
                try:
                    client.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    client.kill()
                    client.wait()
    return version, rows


def trial(args, root, rpc_path, arm, block, number):
    home, profile, state = (root / name for name in ("home", "profile", "anton"))
    home.mkdir()
    trace = root / "trace"
    env = dict(HOME=str(home), ZDOTDIR=str(home), T3CODE_HOME=str(profile),
               STRATA_HOME=str(state), STRATA_TRACE=str(trace), PATH=checkout.PATH,
               SHELL="/bin/zsh", DO_NOT_TRACK="1", LC_ALL="C",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env[name] = str(root / name.lower())
    repo, hashes, _ = checkout.fixture(args, root, env)
    git = lambda path, *commands: checkout.native(env, path, *commands)
    head = git(repo, "rev-parse", "HEAD")
    stage = git(repo, "ls-files", "--stage", "-z")
    builtin = arm == "builtin"
    if not builtin:
        standalone = getattr(args, arm)
        tools = root / "stubs"
        tools.mkdir()
        stub = tools / "launchctl"
        stub.write_text(checkout.LAUNCHCTL)
        stub.chmod(0o755)
        checkout.run(standalone, "install", env={**env, "PATH": f"{tools}:{checkout.PATH}"}, cwd=repo)
        assert (home / "loaded").is_file()
        env["PATH"] = f"{state / 'bin'}:{checkout.PATH}"
        assert (state / "bin/git").samefile(home / ".local/bin/strata-worktrees")
        assert not (state / "bin/git").samefile(standalone)
    (home / ".zprofile").write_text("export PATH=" + shlex.quote(env["PATH"]) + "\n")
    listen = port()
    url = f"http://127.0.0.1:{listen}"
    command = [args.t3, "--host", "127.0.0.1", "--port", str(listen), "--base-dir", profile,
               "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]

    def auth(*flags):
        return checkout.run(args.t3, "auth", *flags, "--base-dir", profile, env=env).decode().strip()

    def caches():
        if builtin:
            return sorted(p.parent / "files" for p in (profile / "caches/worktree-checkouts").glob("*/*/directories")
                          if (p.parent / "index").is_file())
        return sorted(p.parent / "tree" for p in (state / "seeds").rglob("index.sha256"))

    def hit_count():
        return trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0

    trees, verification = [], []
    with service(command, root / "checkout.log", repo, env) as process:
        descriptor = wait(url + "/.well-known/t3/environment", process)
        assert descriptor["serverVersion"] == args.server_version
        assert descriptor["capabilities"]["fastWorktreeCheckout"] is True
        token = auth("session", "issue", "--scope", "source-control:write", "--scope", "filesystem:read",
                     "--scope", "orchestration:read", "--scope", "settings:write", "--ttl", "15m", "--token-only")
        rpc = checkout.PersistentRpc(checkout.NODE, listen, token, env, rpc_path)
        try:
            if builtin:
                rpc.request("server.updateSettings", {"patch": {"fastWorktreeCheckout": True}})
            assert rpc.request("server.getSettings", {})[0]["fastWorktreeCheckout"] is builtin
            for n in range(4):
                prior, hits_old = caches(), hit_count()
                assert len(prior) == int(n > 0)
                reply, _, _ = rpc.request("vcs.createWorktree",
                                          dict(cwd=str(repo), refName="main", newRefName=f"bench-{n}", path=None))
                tree = Path(reply["worktree"]["path"]).resolve(strict=True)
                assert tree.is_relative_to(profile) and tree not in trees
                assert git(tree, "branch", "--show-current").strip() == f"bench-{n}".encode()
                assert git(tree, "rev-parse", "HEAD") == head and git(tree, "ls-files", "--stage", "-z") == stage
                assert not git(tree, "--no-optional-locks", "status", "--porcelain=v1", "-uall")
                assert {name: checkout.sha(tree / name) for name in hashes} == hashes
                shared = sum(any(checkout.apfs_stream(p / name)[0] == checkout.apfs_stream(tree / name)[0]
                                 for p in prior) for name in hashes)
                expected = n > 0 and arm != "rc6"
                assert shared == (len(hashes) if expected else 0)
                assert hit_count() - hits_old == int(expected and arm == "rc7")
                requested = list((state / "seeds").rglob("requested.json"))
                assert bool(requested) == (n > 0 and arm == "rc6")
                verification.append(dict(tree=n, cache_shared_files=shared, seed_hit=hit_count() > hits_old,
                                         adapter_enqueued_miss=bool(requested)))
                trees.append(tree)
                if n == 0:
                    if not builtin:
                        checkout.run(standalone, "register", repo, cwd=repo, env=env)
                        warm = checkout.run(standalone, "warm", cwd=repo, env=env)
                        assert [json.loads(line) for line in warm.splitlines()] == [{"warm": True}]
                    deadline = time.monotonic() + 8
                    while not caches() and time.monotonic() < deadline:
                        time.sleep(.02)
                    assert len(caches()) == 1
        finally:
            rpc.close()

    insert_transcripts(profile / "userdata" / "statev2.sqlite", trees, MESSAGES)
    destinations = list(range(4)) if block == 1 else list(reversed(range(4)))
    with service(command, root / "browser.log", repo, env) as process:
        wait(url + "/.well-known/t3/environment", process)
        pairing = json.loads(auth("pairing", "create", "--json"))["credential"]
        chrome, clicks = probe_browser(root, env, url, pairing, destinations)
    assert hit_count() == sum(r["seed_hit"] for r in verification)
    return dict(arm=arm, block=block, position=number, chrome=chrome, fixture_head=head.decode().strip(),
                native_cache_enabled=builtin, confirmed_checkout_routes=verification,
                destination_order=destinations, warmup=clicks[:4], warm=clicks[4:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "rc6", "rc7", "fixture", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    args.output = args.output.resolve()
    for name in ("t3", "rc6", "rc7", "fixture", "scratch"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    assert CHROME.is_file()
    digests = checkout.verify_inputs(args)
    disk = checkout.run("/bin/df", "-P", args.scratch).decode().splitlines()[-1].split()[0]
    assert "APFS" in checkout.run("/usr/sbin/diskutil", "info", disk).decode()
    root = Path(tempfile.mkdtemp(dir=args.scratch, prefix="thread-ui-"))
    rpc_path = root / "rpc.mjs"
    rpc_path.write_text(checkout.NODE_RPC)
    result = dict(status="RUNNING", arm_orders=checkout.ORDERS, messages_per_thread=MESSAGES,
                  host=checkout.run("/usr/sbin/sysctl", "-n", "hw.model").decode().strip(),
                  macos=checkout.run("sw_vers").decode().splitlines(),
                  git=checkout.run(checkout.GIT,"--version").decode().strip(),
                  node=checkout.run(checkout.NODE,"--version").decode().strip(),
                  artifact_sha256=digests, profiles=[])

    def save():
        target = args.output.with_suffix(".tmp")
        target.write_text(json.dumps(result, indent=2) + "\n")
        target.replace(args.output)

    save()
    for block, order in enumerate(checkout.ORDERS, 1):
        for position, arm in enumerate(order, 1):
            profile = Path(tempfile.mkdtemp(dir=root, prefix=f"block{block}-{arm}-"))
            result["profiles"].append(trial(args, profile, rpc_path, arm, block, position))
            save()
            print(block, arm, flush=True)
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
