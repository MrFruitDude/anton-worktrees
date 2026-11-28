"""Compare packaged T3 thread navigation during a single systemd-style activation."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

BENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCH))
import thread_open
from thread_open_holdout import fixture, manifest, output

spec = importlib.util.spec_from_file_location("qualification", BENCH / "results/t3-linux-5399/harness/qualify.py")
qualification = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qualification)


def trial(root, t3, binary, mode, policy_comparison=False):
    observation = {"mode": mode}
    def setup(env):
        workspace = root / "backlog"
        workspace.mkdir()
        repo = workspace / "repo"
        fixture(repo, 256, 32768, env["PATH"])
        paths = [repo]
        for index in range(8):
            path = workspace / f"linked-{index}"
            output("git", "-C", repo, "worktree", "add", "-q", "--detach", path, env=env)
            paths.append(path)
        state_env = env | {"STRATA_HOME": str(root / "backlog-state")}
        output(binary, "register", repo, env=state_env)
        return paths, state_env, manifest(repo)

    # The pairing credential should not spend its lifetime building the extra
    # worktrees on a busy machine. Keep the first comparison reproducible.
    pending = None
    if policy_comparison:
        private_home = root / "backlog-home"
        private_home.mkdir()
        pending = setup(dict(PATH="/usr/bin:/bin", HOME=str(private_home), LC_ALL="C",
                             GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null"))
    def measure(args, directory, env, url, token, rounds):
        paths, state_env, baseline = pending if pending else setup(env)
        proc = None
        clicks = []
        policies = set()
        counter = -4  # Exclude the four first opens.
        original_http = thread_open.http

        def request(endpoint, data=None, method=None):
            nonlocal counter, proc
            if not endpoint.endswith("/execute/async"):
                return original_http(endpoint, data, method)
            step = counter
            counter += 1
            if step == -4 and policy_comparison:
                ready = endpoint.removesuffix("/async") + "/sync"
                start = time.monotonic()
                while not original_http(ready, {"script": "return document.body.innerText.includes('Synthetic thread 0')",
                                                "args": []})["value"]:
                    if time.monotonic()-start > 75:
                        raise RuntimeError("T3 sidebar did not become ready before the first click")
                    time.sleep(.25)
                observation["sidebar_ready_wait_s"] = time.monotonic()-start
                observation["load_at_first_open"] = list(os.getloadavg())
            if step == 0 and mode != "stock":
                options = ["--backlog"] if mode in ("backlog", "idle-cpu") else []
                policy = ["chrt", "--idle", "0"] if mode == "idle-cpu" else []
                proc = subprocess.Popen(["nice", "-n", "15", "ionice", "-c", "3",
                                         *policy, binary, "maintain", *options], env=state_env,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            active = proc is not None and proc.poll() is None
            reply = original_http(endpoint, data, method)
            if active and proc.poll() is None:
                try:
                    if Path(f"/proc/{proc.pid}/exe").samefile(binary):
                        policies.add(os.sched_getscheduler(proc.pid))
                except ProcessLookupError:
                    pass
                except FileNotFoundError:
                    pass
            if step >= 0:
                clicks.append(dict(ms=reply["value"]["ms"],
                                   process_spanned_http=active and proc.poll() is None))
            return reply

        try:
            with patch.object(thread_open, "http", request):
                cold, warm = thread_open.browser(args, directory, env, url, token, 24)
            reports = []
            if proc:
                stdout, stderr = proc.communicate(timeout=120)
                assert proc.returncode == 0, stderr
                reports = [json.loads(line) for line in stdout.splitlines()]
                assert 1 <= len(reports) <= (8 if mode in ("backlog", "idle-cpu") else 1)
                assert sum(r["bytes_accepted"] for r in reports) > 0
            assert all(manifest(path) == baseline and not output("git", "-C", path, "status", "--porcelain",
                                                                  env=env) for path in paths)
            if mode == "idle-cpu":
                assert policies == {5}, policies  # Linux SCHED_IDLE
            observation.update(clicks=clicks, reports=reports, backlog_checksum=baseline,
                               verified_cpu_policies=sorted(policies))
            return cold, warm
        finally:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                proc.communicate(timeout=10)
    with patch.object(qualification, "browser", measure):
        result = qualification.trial(root, t3, None)
    observation["creates"] = result["creates"]
    observation["fast_worktree_capability"] = result["fast_worktree_capability"]
    observation["browser"] = result["thread_open"]
    assert len(observation["clicks"]) == 24
    return observation


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "binary", "scratch", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--policy-compare", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    digests = {name: qualification.sha(getattr(args, name)) for name in ("t3", "binary")}
    result = (json.loads(args.output.read_text()) if args.resume else dict(trials=[], sha256=digests))
    assert result["sha256"] == digests
    # Rotate the three arms through all three positions.
    arms = ("stock", "backlog", "idle-cpu") if args.policy_compare else ("stock", "single", "backlog")
    for block in range(3):
        order = arms[block:] + arms[:block]
        for mode in order:
            if any(row["block"] == block+1 and row["mode"] == mode for row in result["trials"]):
                continue
            assert qualification.sha(args.binary) == digests["binary"]
            with tempfile.TemporaryDirectory(prefix="backlog-ui-", dir=args.scratch) as tmp:
                row = trial(Path(tmp).resolve(), args.t3.resolve(), args.binary.resolve(), mode, args.policy_compare)
            assert qualification.sha(args.binary) == digests["binary"]
            result["trials"].append(row | {"block": block+1})
            checkpoint = args.output.with_suffix(".tmp")
            checkpoint.write_text(json.dumps(result, indent=2)+"\n")
            checkpoint.replace(args.output)
            print(block+1, mode, sum(c["process_spanned_http"] for c in row["clicks"]), flush=True)
