"""Verify the Linux read-session supervisor with a real compiler and fresh mounts."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
LAB = runpy.run_path(str(HERE.parent / "run.py"))
CAPACITY = LAB["CAPACITY"]
COMPILER = LAB["COMPILER"]
REPLACEMENT = LAB["REPLACEMENT"]
MOUNT = LAB["MOUNT"]
TRACE_PREFIX = "anton-read-session "


def traces(raw):
    assert all(line.startswith(TRACE_PREFIX) for line in raw.splitlines()), raw
    return [json.loads(line.removeprefix(TRACE_PREFIX)) for line in raw.splitlines()]


def measure(tag, root, target, sock, state, args, checkpoint, *, cache=None, gate=None):
    lower, _, tree, ready = target
    source, receipt, out = (root / name for name in ("consumer.rs", "receipt.json", "consumer"))
    source.write_text(COMPILER["SOURCE"])
    assert not receipt.exists() and not out.exists()
    command = [args.supervisor, "--study", args.study, cache or state["cache"], state["generation"], lower, "--",
               sys.executable, "-B", Path(__file__).resolve(), "--consumer", args.rustc, state["relative"],
               source, out, sock, receipt]
    if gate is not None:
        command.extend(gate)
    env = os.environ | {"ANTON_READ_SESSION_TRACE": "1"}
    before = MOUNT.telemetry(sock)
    start = time.monotonic_ns()
    process = subprocess.Popen(command, cwd=tree, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return process, before, start, (tag, ready, receipt, sock, checkpoint)


def collect(pending):
    process, before, start, (tag, ready, receipt, sock, _) = pending
    out, err = process.communicate(timeout=60)
    assert process.returncode == 0 and out == "98\n", err
    wall = COMPILER["elapsed"](start)
    outcome = json.loads(receipt.read_text())
    first = {key: value - before[key] for key, value in outcome["fuse_before_compiler"].items()}
    total, after = COMPILER["counters_delta"](sock, before)
    after_compiler = {key: after[key] - outcome["fuse_after_command"][key] for key in before}
    return dict(arm=tag, fuse_ready_ms=ready, wall_ms=wall, supervisor_trace=traces(err),
                before_compiler_fuse_delta=first, after_command_fuse_delta=after_compiler,
                total_fuse_delta=total, **outcome)


def consumer(tool, relative, source, exe, sock, receipt, *gate):
    tree = Path.cwd()
    if gate:
        ready, release = map(Path, gate)
        ready.touch()
        deadline = time.monotonic() + 15
        while not release.exists():
            assert time.monotonic() < deadline
            time.sleep(0.002)
    before = MOUNT.telemetry(sock)
    cmd = [tool, os.path.relpath(source, tree), "--edition=2021", "--extern", f"zerocopy={relative}",
           "-L", f"dependency={Path(relative).parent}", "-o", os.path.relpath(exe, tree)]
    compiler, compile_cost = LAB["operation"](cmd, tree, sock)
    assert compiler.stdout == compiler.stderr == b""
    result, execute_cost = LAB["operation"]([exe], tree, sock)
    assert result.stdout == b"98\n" and result.stderr == b""
    value = CAPACITY.digest(Path(exe))
    Path(exe).unlink()
    Path(receipt).write_text(json.dumps(dict(compiler=compile_cost, execute=execute_cost,
                                            executable_sha256=value, fuse_before_compiler=before,
                                            fuse_after_command=MOUNT.telemetry(sock))))
    sys.stdout.buffer.write(result.stdout)


def call(args, cache, generation, projection, *command, helper=None, cwd=None):
    env = os.environ | {"ANTON_READ_SESSION_TRACE": "1"}
    return subprocess.run([args.supervisor, "--study", helper or args.study, cache, generation,
                           projection, "--", *command], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=30)


def native_controls(lab, args, state):
    initial = lab / "native"
    initial.mkdir()
    cache = lab / "profile-outside-fuse"
    child = [sys.executable, "-c", "import os,sys; print(os.path.basename(os.getcwd())); print(sys.argv[1]); sys.exit(37)",
             'literal arg with ; * $()']
    fallback = call(args, cache, state["generation"], initial, *child, cwd=initial)
    assert fallback.returncode == 37 and fallback.stdout == "native\nliteral arg with ; * $()\n"
    assert traces(fallback.stderr)[0]["event"] == "cache-bypassed" and not cache.exists()
    missing = call(args, cache, state["generation"], initial, lab / "no-command")
    assert missing.returncode == 127
    bad = lab / "no-execute"
    bad.write_text("ordinary file\n")
    blocked = call(args, cache, state["generation"], initial, bad)
    assert blocked.returncode == 126
    code = "import time; print('ready', flush=True); time.sleep(30)"
    proc = subprocess.Popen(
        [args.supervisor, cache, state["generation"], initial, "--", sys.executable, "-c", code],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=initial)
    try:
        assert proc.stdout.readline() == "ready\n"
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=10)
        assert proc.returncode == -signal.SIGTERM
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return dict(returned_nonzero=fallback.returncode, direct_argv_preserved=True, cwd_preserved=True,
                cache_not_created=True, command_not_found=missing.returncode,
                command_not_executable=blocked.returncode, directed_sigterm_status=proc.returncode)


def cache_controls(lab, args, state, mounted):
    lower, sock, tree, _ = mounted
    before = MOUNT.telemetry(sock)
    unsafe = lab / "unsafe"
    unsafe.mkdir(mode=0o755)
    wrong = lab / "corrupt"
    wrong.mkdir(mode=0o700)
    profile = wrong / f"v1-{state['generation']}-{lower.parent.name}.json"
    profile.write_text("invalid JSON\n")
    profile.chmod(0o600)
    symlink = lab / "symlink"
    symlink.mkdir(mode=0o700)
    sentinel = lab / "sentinel"
    sentinel.write_text("untouched\n")
    (symlink / profile.name).symlink_to(sentinel)
    through = lab / "symlink-parent"
    through.symlink_to(wrong, target_is_directory=True)
    source_alias = lab / "alias-tree"
    source_alias.symlink_to(lower.parent, target_is_directory=True)
    cases = [
        ("unusable_permissions", unsafe, state["generation"], lower, None),
        ("unavailable_cache_parent", lab / "missing" / "cache", state["generation"], lower, None),
        ("invalid_profile", wrong, state["generation"], lower, None),
        ("ignored_profile_symlink", symlink, state["generation"], lower, None),
        ("ignored_cache_symlink", through, state["generation"], lower, None),
        ("invalid_generation_token", wrong, "../escaped", lower, None),
        ("ignored_projection_symlink", wrong, state["generation"], source_alias / "target", None),
        ("missing_helper", state["cache"], state["generation"], lower, lab / "no-helper"),
    ]
    controls = {}
    for label, cache, generation, projection, helper in cases:
        result = call(args, cache, generation, projection, sys.executable, "-c", "raise SystemExit(29)",
                      helper=helper, cwd=tree)
        events = traces(result.stderr)
        assert result.returncode == 29 and events[0]["event"] == "cache-bypassed", events
        assert not result.stdout
        controls[label] = dict(exit_code=result.returncode, cache_bypassed=True)
    assert profile.read_text() == "invalid JSON\n" and sentinel.read_text() == "untouched\n"
    failed_cache = lab / "failed-command"
    failed = call(args, failed_cache, state["generation"], lower,
                  sys.executable, "-c", "raise SystemExit(31)", cwd=tree)
    assert failed.returncode == 31 and not list(failed_cache.iterdir())
    delta, _ = COMPILER["counters_delta"](sock, before)
    assert not any(delta.values())
    return dict(cases=controls, cache_and_symlink_target_unchanged=True, fuse_delta=delta,
                failed_command_never_published=True)


def mount(args, root, state, checkpoint):
    return LAB["independent_mount"](args, root, state["groups"], checkpoint, state["tree"])


def concurrent(lab, args, state, checkpoint):
    cache = lab / "concurrent-cache"
    release = lab / "release-both"
    pending = []
    with ExitStack() as mounts:
        for i in (1, 2):
            root = lab / f"concurrent-{i}"
            root.mkdir()
            mounted = mounts.enter_context(mount(args, root, state, checkpoint))
            pending.append(measure("simultaneous-first", root, mounted, mounted[1], state,
                                   args, checkpoint, cache=cache, gate=[lab / f"ready-{i}", release]))
        deadline = time.monotonic() + 15
        try:
            while not all((lab / f"ready-{i}").exists() for i in (1, 2)):
                assert time.monotonic() < deadline
                time.sleep(0.005)
        finally:
            release.touch()
        rows = [collect(process) for process in pending]
        events = [entry["event"] for row in rows for entry in row["supervisor_trace"]]
        assert events.count("profile-miss") == 2
        assert events.count("profile-published") == events.count("profile-retained") == 1
        saved = list(cache.iterdir())
        assert len(saved) == 1 and LAB["profile_size"](json.loads(saved[0].read_text())) > 0
    return dict(first_processes=2, profiles_published=1, profiles_retained=1, no_temp_files=True)


def direct_compiler(lab, args, state, checkpoint):
    cache = lab / "direct-cache"
    root = lab / "direct"
    samples = []
    for label in ("first", "repeat"):
        root.mkdir()
        with mount(args, root, state, checkpoint) as (lower, sock, tree, ready):
            source, exe = root / "consumer.rs", root / "consumer"
            source.write_text(COMPILER["SOURCE"])
            command = [args.rustc, os.path.relpath(source, tree), "--edition=2021", "--extern",
                       f"zerocopy={state['relative']}", "-L", f"dependency={Path(state['relative']).parent}",
                       "-o", os.path.relpath(exe, tree)]
            start = time.monotonic_ns()
            result = call(args, cache, state["generation"], lower, *command, cwd=tree)
            elapsed = COMPILER["elapsed"](start)
            assert result.returncode == 0 and result.stdout == "", result.stderr
            phase = traces(result.stderr)
            assert phase[0]["event"] == ("profile-miss" if label == "first" else "profile-warmed")
            assert phase[1]["event"] == "command-finished"
            reads = MOUNT.telemetry(sock)
            done = subprocess.run([exe], cwd=tree, capture_output=True, text=True, check=True, timeout=10)
            assert done.stdout == "98\n" and not done.stderr
            samples.append(dict(arm=label, fuse_ready_ms=ready, supervisor_wall_ms=elapsed,
                                supervisor_trace=phase, fuse_total=reads,
                                executable_sha256=CAPACITY.digest(exe), output=done.stdout))
        shutil.rmtree(root)
    before, after = samples
    assert before["executable_sha256"] == after["executable_sha256"]
    assert before["fuse_total"]["bytes"] > 0 and after["fuse_total"]["bytes"] > 0
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "archive", "tool", "mount-binary", "study", "supervisor", "rustc", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve(strict=name != "output"))
    assert not args.output.exists()
    current_ns = os.readlink("/proc/self/ns/mnt")
    parent = os.environ.get("ANTON_SUPERVISOR_PARENT_NS")
    if parent is None:
        env = os.environ | {"ANTON_SUPERVISOR_PARENT_NS": current_ns}
        os.execvpe("unshare", ["unshare", "-Urnm", "--propagation", "private",
                              "--", sys.executable, "-B", *sys.argv], env)
    assert parent != current_ns
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

    assert REPLACEMENT.sha(args.archive) == REPLACEMENT.BASE
    assert REPLACEMENT.sha(args.inventory) == REPLACEMENT.INVENTORY
    _, _, selected, groups = COMPILER["inventory_rows"](args.inventory)
    tree, relative, artifact, donor = selected
    assert REPLACEMENT.sha(donor) == artifact["sha256"]
    report = dict(state="complete", kernel=os.uname().release, filesystem=COMPILER["filesystem"](args.scratch),
                  archive_sha256=REPLACEMENT.BASE, inventory_sha256=REPLACEMENT.INVENTORY,
                  rustc=CAPACITY.command(args.rustc, "-vV").splitlines(),
                  runner_sha256=CAPACITY.digest(Path(__file__)),
                  binaries={key: REPLACEMENT.sha(getattr(args, key))
                            for key in ("supervisor", "study", "mount_binary", "tool", "rustc")})
    with tempfile.TemporaryDirectory(prefix="anton-session-", dir=args.scratch) as temp:
        lab = Path(temp)
        root = lab / "trial"
        layers = lab / "seed-layers"
        layers.mkdir()
        checkpoint = lab / "seed.side"
        manifest = lab / "empty.json"
        manifest.write_text("[]")
        result = json.loads(CAPACITY.command(args.tool, "pack", args.archive, layers, manifest, checkpoint))
        assert result["files"] == 0
        before_checkpoint = CAPACITY.digest(checkpoint)
        state = dict(cache=lab / "profile", tree=tree, relative=relative, groups=groups,
                     generation=hashlib.sha256(f"{REPLACEMENT.BASE}:{before_checkpoint}:{tree}:{artifact['sha256']}".encode()).hexdigest())
        results = []
        for label in ("first", "repeat"):
            root.mkdir()
            with mount(args, root, state, checkpoint) as mounted:
                _, sock, _, _ = mounted
                results.append(collect(measure(label, root, mounted, sock, state, args, checkpoint)))
                if label == "repeat":
                    report["cache_controls"] = cache_controls(lab, args, state, mounted)
            shutil.rmtree(root)
        first, repeat = results
        assert [event["event"] for event in first["supervisor_trace"]] == [
            "profile-miss", "command-finished", "profile-published"], first["supervisor_trace"]
        assert [event["event"] for event in repeat["supervisor_trace"]] == [
            "profile-warmed", "command-finished"], repeat["supervisor_trace"]
        assert first["executable_sha256"] == repeat["executable_sha256"]
        assert first["compiler"]["fuse_delta"]["bytes"] > 0, first
        assert repeat["compiler"]["fuse_delta"]["bytes"] == repeat["compiler"]["fuse_delta"]["reads"] == 0, repeat
        assert first["after_command_fuse_delta"]["bytes"] == repeat["after_command_fuse_delta"]["bytes"] == 0
        saved = list(state["cache"].iterdir())
        assert len(saved) == 1
        profile = json.loads(saved[0].read_text())
        assert repeat["before_compiler_fuse_delta"]["bytes"] == LAB["profile_size"](profile), repeat
        assert state["cache"].stat().st_mode & 0o777 == 0o700 and saved[0].stat().st_mode & 0o777 == 0o600
        report.update(sessions=results, profile=dict(file_bytes=saved[0].stat().st_size,
            selected_pages=len(LAB["pages"](profile)), payload_bytes=LAB["profile_size"](profile),
            directory_mode="0700", profile_mode="0600"), clean_unmounts=True, upper_regular_files=0)
        report["direct_rustc"] = direct_compiler(lab, args, state, checkpoint)
        report["native_fallback"] = native_controls(lab, args, state)
        report["concurrent"] = concurrent(lab, args, state, checkpoint)
        assert CAPACITY.digest(checkpoint) == before_checkpoint
    assert not lab.exists() and REPLACEMENT.sha(args.archive) == REPLACEMENT.BASE
    report.update(scratch_removed=True, archive_unchanged=True)
    with args.output.open("x") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--consumer":
        consumer(*sys.argv[2:])
    else:
        main()
