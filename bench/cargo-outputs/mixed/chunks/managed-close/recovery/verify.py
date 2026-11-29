"""Exercise live close failures and deterministic Linux publish races."""

import argparse
from contextlib import ExitStack
import ctypes
import errno
import fcntl
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
fixture = runpy.run_path(str(HERE.parent / "native-fallback/verify.py"))
run, digest = fixture["run"], fixture["digest"]
MODE_PATH = fixture["MODE"].relative_to("target")
PRIOR_PATH = fixture["PRIOR"].relative_to("target")
PTRACE_TRACEME, PTRACE_CONT, PTRACE_GETREGS, PTRACE_SYSCALL, PTRACE_SETOPTIONS = (0, 7, 12, 24, 0x4200)
RENAMEAT2, NOREPLACE = 316, 1
LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.ptrace.restype = ctypes.c_long


class Registers(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "r15 r14 r13 r12 rbp rbx r11 r10 r9 r8 rax rcx rdx rsi rdi orig_rax rip cs "
        "eflags rsp ss fs_base gs_base ds es fs gs").split()]


def ptrace(request, pid=0, data=None):
    if LIBC.ptrace(request, pid, None, data) == -1:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def trace_me():
    ptrace(PTRACE_TRACEME)


def stop(child):
    if child.returncode is None:
        child.kill()
        child.communicate(timeout=10)


def pause_at_commit(args, destination):
    child = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=trace_me)
    try:
        _, status = os.waitpid(child.pid, 0)
        assert os.WIFSTOPPED(status) and os.WSTOPSIG(status) == signal.SIGTRAP
        ptrace(PTRACE_SETOPTIONS, child.pid, ctypes.c_void_p(1))  # PTRACE_O_TRACESYSGOOD
        while True:
            ptrace(PTRACE_SYSCALL, child.pid)
            _, status = os.waitpid(child.pid, 0)
            if not os.WIFSTOPPED(status):
                child.returncode = os.waitstatus_to_exitcode(status)
                stdout, stderr = child.communicate()
                raise RuntimeError(f"close exited before publish: {child.returncode}: {stderr or stdout}")
            assert os.WSTOPSIG(status) == (signal.SIGTRAP | 0x80)
            frame = Registers()
            ptrace(PTRACE_GETREGS, child.pid, ctypes.byref(frame))
            if frame.orig_rax != RENAMEAT2 or frame.rax != ctypes.c_ulonglong(-errno.ENOSYS).value:
                continue
            with open(f"/proc/{child.pid}/mem", "rb", buffering=0) as memory:
                name = os.pread(memory.fileno(), 512, frame.r10).split(b"\0", 1)[0]
                if name != os.fsencode(destination.name):
                    continue
                stage = os.fsdecode(os.pread(memory.fileno(), 512, frame.rsi).split(b"\0", 1)[0])
            assert frame.r8 == NOREPLACE and stage.startswith(".anton-close-") and "/" not in stage
            ready = destination.parent / stage
            assert (ready / "reopen.json").is_file()
            return child, ready
    except BaseException:
        stop(child)
        raise


def resume(child):
    ptrace(PTRACE_CONT, child.pid)
    return child.communicate(timeout=20)


def receipt(output, generation):
    result = json.loads(output)
    assert result == json.loads((generation / "reopen.json").read_text())
    return result


def checkpointed(stage, result):
    assert result["outcome"] == "checkpointed"
    assert {p.name for p in stage.iterdir()} == {"reopen.json", "checkpoint", "layers"}
    assert (stage / "checkpoint").stat().st_size > 76
    assert {p.name for p in (stage / "layers").iterdir()} == {"upper-00", "upper-01", "work-00", "work-01"}


def refusal(args, output, expected, root):
    result = subprocess.run(args, text=True, capture_output=True, timeout=20)
    assert result.returncode != 0 and not output.exists(), result.stdout
    assert expected.lower() in result.stderr.lower(), result.stderr
    return result.stderr.replace(str(root), "<scratch>").strip().splitlines()[0]


def layer_fixture(layers, lower, value):
    upper = layers / "upper-00"
    folder = upper / MODE_PATH.parent
    folder.mkdir(parents=True)
    (layers / "upper-01").mkdir()
    for index in range(2):
        (layers / f"work-{index:02}").mkdir()
    tree = lower / "tree-00/target"
    content = bytearray((tree / MODE_PATH).read_bytes())
    content[0] ^= value
    (upper / MODE_PATH).write_bytes(content)
    (upper / MODE_PATH).chmod(0o640)
    stamp = 1700000111222333888 + value
    os.utime(upper / MODE_PATH, ns=(stamp, stamp))
    for staged, archived in [(layers / "upper-01", lower / "tree-01/target"),
                              *((p, tree / p.relative_to(upper))
                                for p in (folder, *folder.parents) if p == upper or upper in p.parents)]:
        info = archived.stat()
        staged.chmod(info.st_mode & 0o777)
        os.utime(staged, ns=(info.st_atime_ns, info.st_mtime_ns))
    return digest(upper / MODE_PATH)


def trial(root, tools):
    tool, binary = (tools / name for name in ("anton-checkpoint", "anton-checkpoint-mount"))
    base, prior, metadata = (root / name for name in ("base.anton", "prior.side", "base-metadata"))
    run(tool, "pack-metadata", base, root / "prior-layers", root / "expected.json", prior)
    layer_a, layer_b, native, busy = (root / name for name in ("a", "b", "native", "busy-layers"))
    first, second = (root / f"view-{index:02}/target" for index in range(2))
    third = root / "native-view"
    third.mkdir()
    rejected = {}

    def close(layers, output, checkpoint=prior, meta=metadata, archive=base):
        return [tool, "close", archive, checkpoint, layers, output, "--base-metadata", meta]

    with fixture["lower"](root, binary, prior, "prepare") as lower:
        changed = [layer_fixture(layers, lower, value) for layers, value in ((layer_a, 1), (layer_b, 2))]
        assert changed[0] != changed[1]
        with ExitStack() as mounted:
            fixture["overlay"](mounted, busy, first, lower, 0)
            fixture["overlay"](mounted, native, third, lower, 0)
            (third / "native-added").write_bytes(b"unique native payload")
            os.symlink("native-added", third / "native-link")
            output = root / "busy"
            rejected["active_overlay"] = refusal(close(busy, output), output, "overlay", root)

    output = root / "retained"
    kept = receipt(run(*close(native, output)), output)
    assert kept["outcome"] == "retained" and {p.name for p in output.iterdir()} == {"reopen.json"}
    assert Path(kept["layers"]) == native and Path(kept["checkpoint"]) == prior
    previous = json.loads((root / "base-report.json").read_text())["successor"]["sha256"]
    with fixture["lower"](root, binary, prior, "retain") as lower, ExitStack() as mount:
        fixture["overlay"](mount, native, third, lower, 0)
        assert (third / "native-link").read_bytes() == b"unique native payload"
        assert digest(third / PRIOR_PATH) == previous

    immutable = {path: digest(path) for path in (base, prior, metadata)}
    before = {p: fixture["snapshot"](p) for p in (layer_a, layer_b, native)}
    output = root / "locked"
    lock = os.open(layer_a, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rejected["held_directory_flock"] = refusal(close(layer_a, output), output, "lock", root)
    finally:
        os.close(lock)

    invalid_prior, invalid_meta, invalid_base, symlink = (
        root / name for name in ("bad.side", "damaged-meta", "damaged-base", "linked.side"))
    damaged = bytearray(prior.read_bytes())
    damaged[-1] ^= 1
    invalid_prior.write_bytes(damaged)
    data = bytearray(metadata.read_bytes())
    data[-1] ^= 1
    invalid_meta.write_bytes(data)
    invalid_base.write_bytes(bytes(64))
    symlink.symlink_to(prior)
    for label, args, message in (
        ("bad_previous", {"checkpoint": invalid_prior}, "checksum"),
        ("bad_base_metadata", {"meta": invalid_meta}, "checksum"),
        ("bad_base", {"archive": invalid_base}, "trailer"),
        ("symlink_previous", {"checkpoint": symlink}, "unexpected input type"),
    ):
        output = root / label
        rejected[label] = refusal(close(layer_a, output, **args), output, message, root)
    output = root / "bad-prior-retain"
    rejected["bad_previous_on_native_path"] = refusal(
        close(native, output, checkpoint=invalid_prior), output, "checksum", root)
    assert not list(root.glob(".anton-close-*"))

    output = root / "interrupted"
    child, staging = pause_at_commit(close(layer_a, output), output)
    try:
        checkpointed(staging, json.loads((staging / "reopen.json").read_text()))
        assert not output.exists()
    finally:
        stop(child)
    assert child.returncode == -signal.SIGKILL and not output.exists()
    assert staging.is_dir() and (staging / "reopen.json").is_file()
    for path, expected in before.items():
        assert fixture["snapshot"](path) == expected
    retry = receipt(run(*close(layer_a, output)), output)
    checkpointed(output, retry)

    race = root / "race-winner"
    a, stage_a = pause_at_commit(close(layer_a, race), race)
    try:
        b, stage_b = pause_at_commit(close(layer_b, race), race)
        try:
            assert stage_a != stage_b and not race.exists()
            candidate_a, candidate_b = (digest(stage / "checkpoint") for stage in (stage_a, stage_b))
            assert candidate_a != candidate_b
            out, err = resume(a)
            assert a.returncode == 0, err
            winner = receipt(out, race)
            checkpointed(race, winner)
            initial = race.stat()
            _, err = resume(b)
            assert b.returncode != 0 and "file exists" in err.lower(), err
            assert (race.stat().st_dev, race.stat().st_ino) == (initial.st_dev, initial.st_ino)
            assert digest(race / "checkpoint") == candidate_a
            assert not stage_a.exists() and not stage_b.exists()
        finally:
            stop(b)
    finally:
        stop(a)

    assert {p.name for p in root.glob(".anton-close-*")} == {staging.name}
    for tag, result in (("retry", retry), ("winner", winner)):
        with fixture["lower"](root, binary, Path(result["checkpoint"]), tag) as lower, ExitStack() as mount:
            fixture["overlay"](mount, Path(result["layers"]), first, lower, 0)
            fixture["overlay"](mount, Path(result["layers"]), second, lower, 1)
            assert digest(first / MODE_PATH) == changed[0] and digest(first / PRIOR_PATH) == previous
            assert digest(first / MODE_PATH) != digest(second / MODE_PATH)
            assert not any(p.is_file() for p in Path(result["layers"]).rglob("*"))
    for path, expected in before.items():
        assert fixture["snapshot"](path) == expected
    assert {path: digest(path) for path in immutable} == immutable
    assert not any(os.path.ismount(path) for path in (first, second, third, root / "lower"))
    return dict(refusals=rejected, retained_receipt_readback=True, stop_point="renameat2 entry with RENAME_NOREPLACE",
                interrupted=dict(signal=signal.SIGKILL.value, complete_private_staging=True, final_path_absent=True,
                                 hidden_orphan_count=1, retry_reopened=True, original_layers_intact=True),
                race=dict(distinct_layer_locks=True, both_candidates_staged=True, winner_candidate_sha256=candidate_a,
                          loser_candidate_sha256=candidate_b, loser_errno="EEXIST", winner_unchanged=True,
                          winner_reopened=True),
                mounts_closed=True, immutable_inputs_unchanged=True)


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "--namespace":
        root, bin_dir, parent = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
        assert os.readlink("/proc/self/ns/mnt") != parent
        print(json.dumps(trial(root, bin_dir)))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("bin-dir", "scratch", "output"):
        parser.add_argument(f"--{key}", type=lambda path: Path(path).resolve(), required=True)
    args = parser.parse_args()
    assert os.uname().machine == "x86_64" and not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="close-recovery-", dir=args.scratch) as temp:
        root = Path(temp)
        fixture["fixture"](root, args.bin_dir)
        report = json.loads(run("unshare", "-Urnm", "--propagation", "private", "--",
                               sys.executable, "-B", __file__, "--namespace", root, args.bin_dir,
                               os.readlink("/proc/self/ns/mnt")))
    report.update(state="complete", kernel=os.uname().release, scratch_removed=not root.exists(),
                  runner_sha256=digest(Path(__file__)),
                  binaries_sha256={name: digest(args.bin_dir / name)
                                    for name in ("anton-archive", "anton-checkpoint", "anton-checkpoint-mount")})
    with args.output.open("x") as out:
        json.dump(report, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
