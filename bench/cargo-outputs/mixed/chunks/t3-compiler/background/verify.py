"""Exercise real packaged T3 plus the committed kit and user systemd in disposable profiles."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

import prime

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[5]
CHUNKS = RUNTIME / "bench" / "cargo-outputs" / "mixed" / "chunks"
BENCH = runpy.run_path(str(CHUNKS / "t3-compiler" / "run.py"))
COMPILER = BENCH["COMPILER"]
CAPACITY = BENCH["CAPACITY"]
FIXTURE = BENCH["FIXTURE"]
MOUNT = BENCH["MOUNT"]
STUDY = BENCH["WORKING_SET"]
PINNED_HEAD = "f758d7b"
MARKER = '''import hashlib,json,os,sys
from pathlib import Path
path,cwd,before,after=sys.argv[1:]
assert os.getcwd()==cwd
path=Path(path)
stdout=path.with_suffix(".stdout").read_bytes()
assert stdout==b"98\\n"
assert not path.with_suffix(".stderr").read_bytes()
result=dict(stdout=stdout.decode(),executable_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            started_ns=int(before),ended_ns=int(after))
print("\\n__ANTON_BUILD__"+json.dumps(result)+"\\n")
'''


def run(*args, **kwargs):
    return subprocess.check_output(args, timeout=75, text=True, **kwargs).strip()


def duration(start):
    return (time.monotonic_ns() - start) / 1e6


def wait_path(path, deadline=12):
    timeout = time.monotonic() + deadline
    while not path.is_file():
        if time.monotonic() >= timeout:
            raise TimeoutError(path.name)
        time.sleep(.005)
    return json.loads(path.read_text())


def t3_compile(args, root, tree, relative, rpc, env, gate=None):
    source = root / "consumer.rs"
    source.write_text(COMPILER["SOURCE"])
    executable = root / "consumer"
    assert not executable.exists()
    quoted = shlex.quote(str(executable))
    argv = [args.rustc, os.path.relpath(source, tree), "--edition=2021",
            "--extern", f"zerocopy={relative}", "-L", f"dependency={Path(relative).parent}",
            "-o", os.path.relpath(executable, tree)]
    release_gate = f"; touch {shlex.quote(str(gate))}" if gate else ""
    # The shell starts rustc as an ordinary command. Python only checks its output afterward.
    # Use an on-disk verifier to avoid sending literal newlines through readline.
    receipt = root / "receipt.py"
    receipt.write_text(MARKER)
    post = shlex.join(["/usr/bin/python3", receipt.as_posix(), executable.as_posix(), tree.as_posix()])
    command = (f'before=$(date +%s%N){release_gate}; {shlex.join(map(str, argv))}'
               f' && after=$(date +%s%N) && {quoted} >{quoted}.stdout 2>{quoted}.stderr'
               f' && {post} "$before" "$after"')
    request = rpc | dict(cwd=str(tree), buildCommand=command, builds=1)
    client = subprocess.run(["/usr/bin/node", CHUNKS / "t3-compiler" / "terminal.mjs"],
                            input=json.dumps(request), env=env, capture_output=True,
                            text=True, timeout=70)
    if client.returncode:
        print(client.stderr.replace(str(root), "<trial>"), file=sys.stderr)
        raise RuntimeError("direct PTY command failed")
    response = json.loads(client.stdout)
    sample, = response["samples"]
    assert sample["stdout"] == "98\n"
    assert CAPACITY.digest(executable) == sample["executable_sha256"]
    sample["compiler_shell_ms"] = (sample["ended_ns"] - sample["started_ns"]) / 1e6
    executable.unlink()
    return response


def wait_unit_removed(unit, runtime_dir):
    env = {"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": str(runtime_dir),
           "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime_dir}/bus"}
    timeout = time.monotonic() + 10
    while time.monotonic() < timeout:
        check = subprocess.run(["systemctl", "--user", "show", unit, "--property=LoadState", "--value"],
                               env=env, capture_output=True, text=True, timeout=3)
        if check.stdout.strip() == "not-found":
            return True
        time.sleep(.02)
    return False


def trial(args, root, arm, rows, sidecar, state, saved):
    root.mkdir(mode=0o700)
    index, relative = state["index"], state["relative"]
    with BENCH["profile"](args, root, index) as (trees, env, rpc, t3_state):
        lower, layers, sock = (root / name for name in ("lower", "layers", "stats"))
        lower.mkdir()
        layers.mkdir()
        with MOUNT.mount_lower(CAPACITY, args.mount_binary, args.archive, sidecar, lower, sock) as startup:
            with CAPACITY.connect(layers, trees, lower):
                target = lower / f"tree-{index:02}" / "target"
                _, fresh = STUDY["scan"](args, root, target, sock, state)
                assert fresh["pages"] == 0 and fresh["cost"]["fuse_delta"]["bytes"] == 0
                baseline = MOUNT.telemetry(sock)
                result = dict(arm=arm, t3=t3_state, fuse_start_ms=startup, initial_pages=fresh["pages"])
                job = None
                gate = None
                if arm != "training":
                    digest_before = CAPACITY.digest(saved)
                    jobdir = root / "job"
                    jobdir.mkdir(mode=0o700)
                    config = jobdir / "job.json"
                    mount_stat = lower.stat()
                    job_data = dict(namespace=prime.mount_namespace(), mount=str(lower), lower=str(target),
                                    mount_dev=mount_stat.st_dev, mount_inode=mount_stat.st_ino,
                                    profile=str(saved), helper=str(args.study),
                                    generation=state["generation"] + ("-stale" if arm == "stale" else ""))
                    if arm.startswith("race"):
                        gate = jobdir / "compiler-arrived"
                        job_data["test_gate"] = str(gate)
                    config.write_text(json.dumps(job_data))
                    started = time.monotonic_ns()
                    job = prime.queue(config, args.runtime_dir)
                    result["caller_queue_ms"] = duration(started)
                    acceptance = wait_path(jobdir / "accepted.json")
                    assert acceptance == dict(outside_mount_namespace=True, lower_is_mount=False,
                                              nice=19, io="idle")
                    if gate is None:
                        assert job.wait(timeout=25) == 0
                        result["background_fuse_delta"], baseline = COMPILER["counters_delta"](sock, baseline)

                if job is None:
                    result["terminal"] = t3_compile(args, root, trees[index], relative, rpc, env)
                else:
                    try:
                        result["terminal"] = t3_compile(args, root, trees[index], relative, rpc, env, gate)
                    finally:
                        assert job.wait(timeout=25) == 0
                    outcome = wait_path(jobdir / "outcome.json")
                    assert wait_unit_removed(outcome.pop("unit"), args.runtime_dir)
                    result.update(background=outcome, transient_unit_collected=True,
                                  private_socket_removed=not (jobdir / "job.sock").exists(),
                                  profile_unchanged=CAPACITY.digest(saved) == digest_before)
                    assert result["profile_unchanged"] and result["private_socket_removed"]
                delta, _ = COMPILER["counters_delta"](sock, baseline)
                result["terminal_and_overlapping_worker_fuse_delta"] = delta

                if arm == "training":
                    learned, result["learned"] = STUDY["scan"](args, root, target, sock, state)
                    assert result["learned"]["selected_artifact_pages"] > 0 and delta["bytes"] > 0
                    saved.write_text(json.dumps(learned, separators=(",", ":")))
                    saved.chmod(0o600)
                elif gate:
                    sample, = result["terminal"]["samples"]
                    worker = outcome["worker"]
                    overlap = min(sample["ended_ns"], worker["ended_ns"]) - max(
                        sample["started_ns"], worker["started_ns"])
                    result["compiler_worker_overlap_ms"] = max(0, overlap) / 1e6
                elif arm == "ahead":
                    assert outcome["state"] == "success"
                    assert result["background_fuse_delta"]["bytes"] > 0 and delta["bytes"] == 0
                elif arm == "stale":
                    assert outcome["state"] == "bypass" and outcome["worker"]["reason"] == "generation_mismatch"
                    assert result["background_fuse_delta"]["bytes"] == 0 and delta["bytes"] > 0
                assert not any(file.is_file() for file in layers.glob("upper-*/**/*"))
                assert CAPACITY.verify(rows, trees, {}) == len(rows)
                result.update(verified_artifact_hashes=len(rows), clean_worktrees=len(trees))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("kit", "t3", "archive", "inventory", "rustc", "runtime-dir", "scratch", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve(strict=name != "output"))
    if args.output.exists():
        parser.error("choose a new output path")
    args.tool = args.kit / "anton-checkpoint"
    args.mount_binary = args.kit / "anton-checkpoint-mount"
    args.study = args.kit / "anton-working-set-study"
    namespaces = [os.readlink(f"/proc/self/ns/{name}") for name in ("user", "mnt", "net")]
    prior = os.environ.get("ANTON_IDLE_NS")
    if prior is None:
        env = os.environ | {"ANTON_IDLE_NS": ",".join(namespaces)}
        os.execvpe("unshare", ["unshare", "-Urnm", "--propagation", "private", "--",
                              sys.executable, "-B", *sys.argv], env)
    assert all(a != b for a, b in zip(namespaces, prior.split(","), strict=True))
    run("ip", "link", "set", "lo", "up")
    assert [row.split()[0] for row in run("ip", "-br", "link").splitlines()] == ["lo"]
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, LC_ALL="C")
    rows, expected, _ = FIXTURE.plan(args.inventory)
    _, _, selected, _ = COMPILER["inventory_rows"](args.inventory)
    index, relative, artifact, _ = selected
    state = dict(index=index, relative=relative, target_artifact=Path(relative).relative_to("target").as_posix())
    commit = run("git", "-C", RUNTIME, "rev-parse", PINNED_HEAD)
    result = dict(state="running", kit_commit=commit, t3=run(args.t3, "--version"),
                  systemd=run("systemd-run", "--version").splitlines()[0], loopback_only=True,
                  kit_sha256={p.name: CAPACITY.digest(p) for p in sorted(args.kit.iterdir()) if p.is_file()},
                  archive_sha256=CAPACITY.digest(args.archive), inventory_sha256=CAPACITY.digest(args.inventory),
                  selected_artifact=artifact, runs=[])

    def save():
        tmp = args.output.with_name(args.output.name + ".tmp")
        tmp.write_text(json.dumps(result, indent=2) + "\n")
        tmp.replace(args.output)

    save()
    try:
        with tempfile.TemporaryDirectory(prefix="ip-", dir=args.scratch) as tmp:
            lab = Path(tmp)
            sidecar, pack = FIXTURE.stage_checkpoint(args, lab, rows, expected)
            state["generation"] = hashlib.sha256(
                f"{result['archive_sha256']}:{pack['sha256']}:{index}:{artifact['sha256']}".encode()
            ).hexdigest()
            saved = lab / "learned.json"
            for arm in ("training", "ahead", "stale", "race1", "race2"):
                record = trial(args, lab / arm, arm, rows, sidecar, state, saved)
                result["runs"].append(record)
                print(arm, record.get("compiler_worker_overlap_ms"),
                      record["terminal_and_overlapping_worker_fuse_delta"], flush=True)
                save()
            outputs = [row["terminal"]["samples"][0]["executable_sha256"] for row in result["runs"]]
            assert len(set(outputs)) == 1
            assert any(record.get("compiler_worker_overlap_ms", 0) > 0 for record in result["runs"])
        result.update(state="complete", scratch_removed=not lab.exists())
        save()
    except BaseException as error:
        result.update(state="failed", error_type=type(error).__name__)
        save()
        raise


if __name__ == "__main__":
    main()
