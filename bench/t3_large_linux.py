"""Measure packaged T3 worktree RPCs with stock Git and the foreground seed adapter."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

from thread_open import port, service

ROOT = Path(__file__).resolve().parents[1]
RESULT = ROOT / "bench/results/t3-large-linux-rc1.json"

NODE_RPC = r'''
import readline from 'node:readline';
const cfg = JSON.parse(process.env.ANTON_FIXTURE_RPC);
delete process.env.ANTON_FIXTURE_RPC;
const base = `http://127.0.0.1:${cfg.port}`;
const ticketResponse = await fetch(base + '/api/auth/websocket-ticket', {
  method: 'POST', headers: {authorization: 'Bearer ' + cfg.token}
});
if (!ticketResponse.ok) throw Error('ticket HTTP ' + ticketResponse.status);
const {ticket} = await ticketResponse.json();
const ws = new WebSocket(base.replace('http:', 'ws:') +
  '/ws?orchestrationProtocol=2&wsTicket=' + encodeURIComponent(ticket));
let nextId = 0, active = null, queue = [];
function pump() {
  if (!active && queue.length && ws.readyState === WebSocket.OPEN) {
    active = queue.shift();
    active.id = String(++nextId);
    active.start = performance.now();
    ws.send(JSON.stringify({_tag:'Request', id:active.id, tag:active.tag,
      payload:active.payload, headers:[]}));
  }
}
ws.onopen = () => { console.log(JSON.stringify({ready:true})); pump(); };
ws.onmessage = ({data}) => {
  const message = JSON.parse(data);
  if (message._tag !== 'Exit' || !active || message.requestId !== active.id) return;
  console.log(JSON.stringify({exit:message.exit, server_roundtrip_ms:performance.now()-active.start}));
  active = null; pump();
};
ws.onerror = () => { console.error('websocket error'); process.exit(2); };
const input = readline.createInterface({input: process.stdin});
input.on('line', line => { queue.push(JSON.parse(line)); pump(); });
input.on('close', () => { setTimeout(() => ws.close(), 100); });
'''


def run(*args, env=None, text=True, capture=True):
    return subprocess.run(args, env=env, check=True, text=text,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None)


def output(*args, env=None):
    return run(*args, env=env).stdout.strip()


def make_fixture(repo: Path, files: int, size: int, env: dict[str, str]) -> dict:
    repo.mkdir()
    output("git", "init", "-q", "-b", "main", str(repo), env=env)
    rng = random.Random(109)
    for i in range(files):
        path = repo / f"blob-{i:02}.bin"
        path.write_bytes(rng.randbytes(size))
    output("git", "-C", str(repo), "config", "user.name", "T3 benchmark", env=env)
    output("git", "-C", str(repo), "config", "user.email", "bench@example.invalid", env=env)
    output("git", "-C", str(repo), "add", "-A", env=env)
    output("git", "-C", str(repo), "commit", "-qm", "large deterministic fixture", env=env)
    output("git", "-C", str(repo), "gc", "--aggressive", "--prune=now", env=env)
    pack = list((repo / ".git/objects/pack").glob("*.pack"))
    if len(pack) != 1:
        raise RuntimeError(f"expected one packed Git object database, got {len(pack)}")
    return {
        "head": output("git", "-C", str(repo), "rev-parse", "HEAD", env=env),
        "tree": output("git", "-C", str(repo), "rev-parse", "HEAD^{tree}", env=env),
        "pack_bytes": pack[0].stat().st_size,
        "fixture_sha256": manifest(repo, env),
        "tracked_files": files,
        "logical_bytes": files * size,
    }


def manifest(repo: Path, env: dict[str, str]) -> str:
    digest = hashlib.sha256()
    paths = output("git", "-C", str(repo), "ls-files", "-z", env=env).split("\0")
    for raw in sorted(p for p in paths if p):
        path = repo / raw
        digest.update(raw.encode() + b"\0")
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def make_env(root: Path, git_path: str, state: Path, shim: Path | None = None) -> dict[str, str]:
    home = root / "home"
    home.mkdir(exist_ok=True)
    search = [str(Path(git_path).parent), "/usr/bin", "/bin"]
    if shim:
        search.insert(0, str(shim))
    env = {
        "HOME": str(home), "PATH": os.pathsep.join(search), "LANG": "C.UTF-8",
        "DO_NOT_TRACK": "1", "GIT_CONFIG_NOSYSTEM": "1", "STRATA_HOME": str(state),
        "STRATA_TRACE": str(root / "trace"), "T3CODE_HOME": str(root / "profile"),
        "XDG_CONFIG_HOME": str(root / "xdg-config"),
        "XDG_DATA_HOME": str(root / "xdg-data"),
        "XDG_CACHE_HOME": str(root / "xdg-cache"),
        "XDG_STATE_HOME": str(root / "xdg-state"),
    }
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        Path(env[key]).mkdir()
    Path(env["T3CODE_HOME"]).mkdir()
    return env


class PersistentRpc:
    def __init__(self, node: Path, port_number: int, token: str, env: dict[str, str], script: Path):
        self.process = subprocess.Popen(
            [str(node), str(script)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
            env={**env, "ANTON_FIXTURE_RPC": json.dumps({"port": port_number, "token": token})},
        )
        ready = self.process.stdout.readline()
        if not json.loads(ready).get("ready"):
            raise RuntimeError(f"WebSocket RPC startup failed: {ready}; {self.process.stderr.read()}")

    def request(self, tag: str, payload: dict) -> tuple[dict, float, float]:
        start = time.perf_counter_ns()
        self.process.stdin.write(json.dumps({"tag": tag, "payload": payload}) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        outer_ms = (time.perf_counter_ns() - start) / 1e6
        if not line:
            raise RuntimeError("persistent WebSocket RPC exited unexpectedly")
        result = json.loads(line)
        exit_data = result["exit"]
        if exit_data.get("_tag") != "Success":
            raise RuntimeError(f"{tag}: {json.dumps(exit_data)[:800]}")
        return exit_data["value"], float(result["server_roundtrip_ms"]), outer_ms

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=2)


def trace_hits(path: Path) -> int:
    return path.read_text().splitlines().count("seed-hit") if path.exists() else 0


def btrfs_du(*paths: Path) -> str:
    result = subprocess.run(["btrfs", "filesystem", "du", "--raw", "-s", *map(str, paths)],
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        return "unavailable: " + result.stderr.strip()
    return result.stdout.strip()


def run_arm(args, root: Path, repo: Path, fixture: dict, label: str, state: Path,
            shim: Path | None, pair: int) -> dict:
    root.mkdir()
    env = make_env(root, str(args.git.resolve()), state, shim)
    # Use real installed T3; each arm gets a fresh, isolated profile, state and server.
    server_port = port()
    url = f"http://127.0.0.1:{server_port}"
    command = [str(args.t3), "--host", "127.0.0.1", "--port", str(server_port),
               "--base-dir", env["T3CODE_HOME"], "--no-browser",
               "--auto-bootstrap-project-from-cwd", "--log-level", "error"]
    server_env = {**env, "STRATA_HOME": str(state)}
    trace = Path(env["STRATA_TRACE"])
    with service(command, root / "t3.log", repo, server_env) as process:
        deadline = time.monotonic() + 90
        descriptor = None
        while process.poll() is None and time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(url + "/.well-known/t3/environment", timeout=1) as response:
                    descriptor = json.load(response)
                break
            except OSError:
                time.sleep(0.1)
        if descriptor is None:
            log_tail = (root / "t3.log").read_text(errors="replace")[-2000:]
            raise RuntimeError(f"T3 startup timed out after 90s at {url}; log tail: {log_tail}")
        token = output(str(args.t3), "auth", "session", "issue",
                       "--base-dir", env["T3CODE_HOME"],
                       "--scope", "source-control:write", "--scope", "filesystem:read",
                       "--scope", "orchestration:read", "--scope", "settings:write",
                       "--ttl", "15m", "--token-only", env=server_env)
        record = {"arm": label, "pair": pair,
                  "server_version": descriptor.get("serverVersion"),
                  "capability_names": sorted(descriptor.get("capabilities", {})),
                  "seed_hits": 0}
        rpc = PersistentRpc(args.node, server_port, token, server_env, args.rpc_js)
        try:
            settings, settings_roundtrip, settings_outer = rpc.request("server.getSettings", {})
            key = "fastWorktreeCheckout"
            record["fast_checkout_default"] = settings.get(key)
            record["fast_checkout_capability"] = descriptor.get("capabilities", {}).get(key)
            record["settings_rpc_ms"] = settings_roundtrip
            record["settings_rpc_outer_ms"] = settings_outer
            if label == "fast-checkout-true-control":
                try:
                    updated, _, _ = rpc.request("server.updateSettings", {"patch": {key: True}})
                    settings, _, _ = rpc.request("server.getSettings", {})
                    record["fast_checkout_update"] = updated.get(key)
                    record["fast_checkout_after"] = settings.get(key)
                    record["fast_checkout_update_error"] = None
                except RuntimeError as error:
                    record["fast_checkout_update_error"] = str(error)

            creates = []
            for index, phase in enumerate(("cold-profile-first-create", "warm-profile-second-create")):
                branch = f"bench-large-{pair}-{label.replace('-', '')}-{index}"
                start_hits = trace_hits(trace)
                payload = {"cwd": str(repo), "refName": "main", "newRefName": branch, "path": None}
                worktree, rpc_ms, outer_ms = rpc.request("vcs.createWorktree", payload)
                path = Path(worktree["worktree"]["path"]).resolve(strict=True)
                expected_parent = (Path(env["T3CODE_HOME"]) / "worktrees" / "fixture").resolve()
                if path.parent != expected_parent:
                    raise RuntimeError(f"unexpected T3 worktree path {path}")
                hit_delta = trace_hits(trace) - start_hits
                if label == "strata-seeded" and hit_delta != 1:
                    raise RuntimeError(f"seed-hit expected once for foreground checkout, got {hit_delta}")

                status_start = time.perf_counter_ns()
                selected_git = shutil.which("git", path=env["PATH"])
                status = subprocess.run([selected_git, "-C", str(path), "status", "--porcelain=v1"],
                                        env=env, check=True, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
                status_ms = (time.perf_counter_ns() - status_start) / 1e6
                if status.stdout:
                    raise RuntimeError(f"new checkout is unexpectedly dirty: {status.stdout[:300]!r}")
                read_start = time.perf_counter_ns()
                with (path / "blob-00.bin").open("rb", buffering=0) as file:
                    first = file.read(4096)
                first_read_ms = (time.perf_counter_ns() - read_start) / 1e6
                if first != (repo / "blob-00.bin").read_bytes()[:4096]:
                    raise RuntimeError("first-file read does not match source")
                head = output(str(args.git), "-C", str(path), "rev-parse", "HEAD", env=env)
                tree = output(str(args.git), "-C", str(path), "rev-parse", "HEAD^{tree}", env=env)
                actual_branch = output(str(args.git), "-C", str(path), "branch", "--show-current", env=env)
                checksum = manifest(path, env)
                if (head != fixture["head"] or tree != fixture["tree"] or actual_branch != branch
                        or checksum != fixture["fixture_sha256"]):
                    raise RuntimeError("worktree HEAD/tree/content checksum differs from packed source")
                usage_paths = [repo, path]
                if label == "strata-seeded":
                    usage_paths.insert(1, state / "seeds")
                worktree_storage = btrfs_du(*usage_paths)
                _, remove_ms, remove_outer_ms = rpc.request("vcs.removeWorktree",
                    {"cwd": str(repo), "path": str(path), "force": True})
                if path.exists():
                    raise RuntimeError("T3 removeWorktree did not remove the checkout")
                creates.append({
                    "phase": phase, "create_rpc_ms": rpc_ms, "create_rpc_outer_ms": outer_ms,
                    "first_status_ms": status_ms, "first_file_read_4k_ms": first_read_ms,
                    "branch": actual_branch, "head": head, "tree": tree, "content_sha256": checksum,
                    "seed_hits": hit_delta, "remove_rpc_ms": remove_ms,
                    "remove_rpc_outer_ms": remove_outer_ms,
                    "btrfs_usage_repo_seed_worktree": worktree_storage,
                })
            record.update({"creates": creates, "seed_hits": sum(row["seed_hits"] for row in creates)})
        finally:
            rpc.close()
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--t3", type=Path, default=Path(shutil.which("t3") or ""))
    parser.add_argument("--strata", type=Path, default=Path("../t3-qualification/release-verification/linux/strata-worktrees"))
    parser.add_argument("--git", type=Path, default=Path(shutil.which("git") or ""))
    parser.add_argument("--node", type=Path, default=Path(shutil.which("node") or ""))
    parser.add_argument("--scratch", type=Path, default=Path("/home/mrfruitdude/.t3/scratch"))
    parser.add_argument("--output", type=Path, default=RESULT)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--files", type=int, default=32)
    parser.add_argument("--file-bytes", type=int, default=4 * 1024 * 1024)
    parser.add_argument("--no-throttle", action="store_true")
    args = parser.parse_args()
    for binary in (args.t3, args.strata, args.git, args.node):
        if not binary.is_file() or not os.access(binary, os.X_OK):
            parser.error(f"required executable not found: {binary}")
    args.scratch = args.scratch.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    mount_type = output("findmnt", "-n", "-o", "FSTYPE", "-T", str(args.scratch))
    if mount_type != "btrfs":
        parser.error(f"scratch must be on Btrfs, got {mount_type} at {args.scratch}")
    if not args.no_throttle:
        os.nice(15)
        allowed = os.sched_getaffinity(0)
        os.sched_setaffinity(0, {min(allowed)})

    rng = random.Random(503)
    arms = ["stock", "strata-seeded", "fast-checkout-true-control"]
    out = {
        "platform": platform.platform(), "kernel": platform.release(), "filesystem": "Btrfs",
        "git_version": output(str(args.git), "--version"),
        "git_path": str(args.git.resolve()),
        "t3_version": output(str(args.t3), "--version"),
        "t3_path": str(args.t3.resolve()),
        "t3_launcher_sha256": hashlib.file_digest(args.t3.open("rb"), "sha256").hexdigest(),
        "strata_version": output(str(args.strata), "--version"),
        "strata_sha256": hashlib.file_digest(args.strata.open("rb"), "sha256").hexdigest(),
        "btrfs_mount_options": output("findmnt", "-n", "-o", "OPTIONS", "-T", str(args.scratch)),
        "fixture_parameters": {"files": args.files, "file_bytes": args.file_bytes,
                               "pairs": args.pairs, "random_seed": 109},
        "logical_cpus": os.cpu_count(),
        "load_average_at_start": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
        "timing_semantics": {
            "cold_profile_first_create": "first RPC in a new T3 profile/process; kernel page cache was not flushed",
            "warm_profile_second_create": "second RPC in the same profile/process after first status/read/content verification; data page cache is expected warm",
            "rpc": "persistent authenticated WebSocket; server round-trip and Python call wall time recorded",
        },
        "throttle": "nice +15, one allowed CPU" if not args.no_throttle else "none",
        "pairs": [],
    }
    tmp = Path(tempfile.mkdtemp(prefix="t3-large-linux-", dir=args.scratch))
    args.rpc_js = tmp / "persistent_rpc.mjs"
    args.rpc_js.write_text(NODE_RPC)
    try:
        fixture_home = tmp / "fixture-home"
        fixture_home.mkdir()
        fixture_env = {"HOME": str(fixture_home), "PATH": f"{args.git.parent}:/usr/bin:/bin",
                       "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1"}
        repo = tmp / "fixture"
        fixture = make_fixture(repo, args.files, args.file_bytes, fixture_env)
        out["fixture" ] = fixture
        seed_root = tmp / "prepared-seed-state"
        seed_env = {**fixture_env, "STRATA_HOME": str(seed_root), "STRATA_TRACE": str(tmp / "prepare.trace")}
        prep_start = time.perf_counter_ns()
        output(str(args.strata), "register", str(repo), env=seed_env)
        warm_output = output(str(args.strata), "warm", env=seed_env)
        warm_result = json.loads(warm_output)
        if not warm_result.get("warm"):
            raise RuntimeError(f"private seed preparation failed: {warm_output}")
        seed_prep_ms = (time.perf_counter_ns() - prep_start) / 1e6
        seed_trees = list(seed_root.glob("seeds/*/rust-v1/*/*/tree"))
        if not seed_trees:
            raise RuntimeError(f"prepared seed tree not found below {seed_root}")
        out["seed_preparation"] = {
            "elapsed_ms": seed_prep_ms, "warm_result": warm_result,
            "seed_tree": str(seed_trees[0].relative_to(tmp)),
            "btrfs_usage_repo_seed": btrfs_du(repo, seed_root / "seeds"),
            "seed_tree_du_bytes": int(output("du", "-s", "-B1", str(seed_trees[0])).split()[0]),
        }
        shim_root = tmp / "git-shim"
        shim_root.mkdir()
        (shim_root / "git").symlink_to(args.strata.resolve())
        # Ensure no discovery/periodic worker mutates the measured tree during the run.
        out["maintenance"] = "no service installed or started; only foreground T3 Git calls"
        if hasattr(os, "sched_getaffinity"):
            out["cpu_affinity"] = sorted(os.sched_getaffinity(0))
        for pair in range(args.pairs):
            order = list(arms)
            rng.shuffle(order)
            pair_rows = []
            for label in order:
                arm_root = tmp / f"pair-{pair}-{label}"
                if label == "strata-seeded":
                    state = seed_root
                    shim = shim_root
                elif label == "fast-checkout-true-control":
                    state = tmp / f"state-{pair}-{label}"
                    shim = None
                else:
                    state = tmp / f"state-{pair}-{label}"
                    shim = None
                row = run_arm(args, arm_root, repo, fixture, label, state, shim, pair)
                pair_rows.append(row)
            out["pairs"].append({"pair": pair, "order": order,
                                 "load_average": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
                                 "runs": pair_rows})
            args.output.write_text(json.dumps(out, indent=2).replace(str(tmp), "<fixture>").replace(str(Path.home()), "<home>") + "\n")
        out["thread_open"] = {"status": "NOT_RUN", "reason": "headless isolated RPC host; no T3 browser/profile UI timing in this targeted checkout test"}
        args.output.write_text(json.dumps(out, indent=2).replace(str(tmp), "<fixture>").replace(str(Path.home()), "<home>") + "\n")
    finally:
        if (tmp / "prepared-seed-state").is_dir():
            cleanup_env = {
                "HOME": str(tmp / "fixture-home"),
                "PATH": f"{args.git.parent}:/usr/bin:/bin",
                "STRATA_HOME": str(tmp / "prepared-seed-state"),
                "GIT_CONFIG_NOSYSTEM": "1",
            }
            cleanup = subprocess.run([str(args.strata), "clear-seeds"], env=cleanup_env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if cleanup.returncode:
                raise RuntimeError(f"failed to clear disposable prepared seed: {cleanup.stderr.strip()}")
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
