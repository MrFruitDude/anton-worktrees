"""Extend the parent Cargo fixture with an isolated Mozilla sccache control."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import cache_trial as trial

ORDERS = (("stock", "sccache", "seed"), ("seed", "sccache", "stock"))


def daemon_usage(pid):
    proc = Path(f"/proc/{pid}")
    fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
    io = dict(line.split(": ") for line in (proc / "io").read_text().splitlines())
    ticks = sum(int(fields[index]) for index in (11, 12, 13, 14))
    return {"cpu_ticks_including_waited_children": ticks, "write_bytes": int(io["write_bytes"])}


def daemon_delta(before, after):
    ticks = after["cpu_ticks_including_waited_children"] - before["cpu_ticks_including_waited_children"]
    return {"cpu_ms_including_waited_children": 1000 * ticks / os.sysconf("SC_CLK_TCK"),
            "write_bytes": after["write_bytes"] - before["write_bytes"]}


@contextmanager
def private_server(root, binary, local_temp):
    name = "anton-sccache-" + uuid.uuid4().hex
    daemon_home = root / "daemon-home"
    daemon_home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(daemon_home), "LANG": "C",
           "XDG_CONFIG_HOME": str(daemon_home / "config"), "TMPDIR": str(local_temp),
           "SCCACHE_DIR": str(root / "disk-cache"), "SCCACHE_SERVER_UDS": r"\x00" + name}

    def cli(*args):
        return subprocess.check_output([binary, *args], cwd=root, env=env, text=True, timeout=45).strip()

    startup = cli("--start-server")
    try:
        sockets = subprocess.check_output(["ss", "-xlpn"], env=env, text=True, timeout=15)
        own_socket, = [line for line in sockets.splitlines() if "@" + name in line]
        pid = int(re.search(r"pid=(\d+)", own_socket)[1])
        yield env, cli, pid, startup
    finally:
        cli("--stop-server")
        sockets = subprocess.check_output(["ss", "-xlpn"], env=env, text=True, timeout=15)
        assert "@" + name not in sockets


def measure_build(command, cwd, env):
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        started = time.monotonic_ns()
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=stdout, stderr=stderr)
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
        elapsed = (time.monotonic_ns() - started) / 1e6
        stdout.seek(0)
        result = stdout.read()
        if process.returncode:
            stderr.seek(0)
            raise RuntimeError(stderr.read().decode() + result.decode())
        return {"wall_ms": round(elapsed, 2), "cpu_ms": round(1000 * (usage.ru_utime + usage.ru_stime), 2),
                "process_output_blocks": usage.ru_oublock}, result


def with_sccache(root, cargo, registry, binary):
    with (tempfile.TemporaryDirectory(prefix="scc-", dir="/tmp") as local_temp,
          private_server(root, binary, local_temp) as (env, cli, pid, startup)):
        original = trial.measure
        phases = []

        def stats():
            return json.loads(cli("--show-stats", "--stats-format", "json"))

        baseline = stats()
        baseline_usage = daemon_usage(pid)

        def measured(command, cwd, build_env):
            if command[:2] != ["cargo", "build"]:
                return original(command, cwd, build_env)
            build_env = {**build_env, "RUSTC_WRAPPER": str(binary),
                         "SCCACHE_DIR": env["SCCACHE_DIR"],
                         "SCCACHE_SERVER_UDS": env["SCCACHE_SERVER_UDS"]}
            phase = len(phases)
            phases.append(cwd.name)
            if phase > 1:
                return measure_build(command, cwd, build_env)
            before = daemon_usage(pid)
            metrics, result = measure_build(command, cwd, build_env)
            after = daemon_usage(pid)
            metrics["daemon"] = daemon_delta(before, after)
            metrics["sccache_stats_after"] = stats()
            return metrics, result

        with patch.object(trial, "measure", measured):
            result = trial.study(root, cargo, registry, "stock")
        result["policy"] = "sccache"
        result["sccache"] = {"socket_type": "private abstract Unix socket", "startup": startup,
                            "tuning": "defaults", "initial_stats": baseline, "final_stats": stats(),
                            "whole_fixture_daemon": daemon_delta(baseline_usage, daemon_usage(pid)),
                            "ordered_build_calls": phases}
        return result


def verify(row):
    checks = row["checks"]
    assert checks["initial_values"] == ["11 1", "11 1"]
    assert checks["initial_executable_inodes_distinct"] and checks["library_inodes_distinct"]
    assert checks["after_concurrent_edits"] == checks["after_b_recheck"] == ["12 1", "13 1"]
    assert checks["b_runs_after_a_clean"] == checks["b_after_rebuild"] == "13 1"
    assert all(row["b_after_clean"]["fresh"].values())
    if row["policy"] == "seed":
        assert row["b"]["fresh"]["memchr"] and checks["seed_and_checkout_library_hash_match"]
        assert checks["seed_and_checkout_library_inodes_distinct"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cargo", "registry", "sccache", "archive", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name in ("cargo", "registry", "sccache", "archive"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    release_digest = "c9f6c5a3ae84d9da0956b28c357a365827bda33f3383647fc0b67484c74a5ea9"
    assert trial.digest(args.archive) == release_digest
    result = {"state": "running", "orders": ORDERS, "runs": [],
              "cargo": subprocess.check_output([args.cargo, "-V"], text=True).strip(),
              "sccache": subprocess.check_output([args.sccache, "-V"], text=True).strip(),
              "archive_sha256": release_digest, "binary_sha256": trial.digest(args.sccache),
              "fixture_sha256": trial.digest(HERE.parent / "cache_trial.py"),
              "runner_sha256": trial.digest(Path(__file__))}
    assert result["cargo"].startswith("cargo 1.100.1") and result["sccache"] == "sccache 0.20.1"

    def save():
        temporary = args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, indent=2) + "\n")
        temporary.replace(args.output)

    save()
    try:
        for block, order in enumerate(ORDERS, 1):
            for policy in order:
                with tempfile.TemporaryDirectory(prefix="trial-", dir=HERE) as raw:
                    root = Path(raw)
                    if policy == "sccache":
                        row = with_sccache(root, args.cargo, args.registry, args.sccache)
                    else:
                        row = trial.study(root, args.cargo, args.registry, policy)
                    verify(row)
                    result["runs"].append(dict(row, block=block))
                    save()
                    print(block, policy, row["a"]["wall_ms"], row["b"]["wall_ms"], flush=True)
        result["state"] = "complete"
    except BaseException as exc:
        result["state"] = "failed"
        result["error"] = type(exc).__name__
        raise
    finally:
        save()


if __name__ == "__main__":
    main()
