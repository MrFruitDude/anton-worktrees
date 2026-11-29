"""Exercise opt-in checkpoint automation through transient systemd user services."""

import argparse
from contextlib import ExitStack, contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
fixture = runpy.run_path(str(HERE.parent / "native-fallback/verify.py"))
run, digest = fixture["run"], fixture["digest"]
MODE = fixture["MODE"].relative_to("target")
PRIOR = fixture["PRIOR"].relative_to("target")
SCRIPT = Path(__file__).resolve()
UNSHARE = shutil.which("unshare")


def private(action, *args):
    return [UNSHARE, "-Urnm", "--propagation", "private", "--", sys.executable,
            "-B", SCRIPT, action, *args]


def wait_for(path, seconds):
    deadline = time.monotonic() + seconds
    while not path.is_file():
        if time.monotonic() > deadline:
            raise TimeoutError(path.name)
        time.sleep(0.02)


def seed(root, tools):
    archive, metadata = root / "base.anton", root / "base-metadata"
    prior, store, layers = root / "prior.side", root / "store", root / "initial-layers"
    packer = tools / "anton-checkpoint"
    run(packer, "pack-metadata", archive, root / "prior-layers", root / "expected.json", prior)
    store.mkdir(mode=0o700)
    layers.mkdir(mode=0o700)
    for index in range(2):
        target = root / f"view-{index:02}/target"
        upper, work = (layers / f"{kind}-{index:02}" for kind in ("upper", "work"))
        upper.mkdir()
        work.mkdir()
        src = target.stat()
        upper.chmod(src.st_mode & 0o777)
        os.utime(upper, ns=(src.st_atime_ns, src.st_mtime_ns))
    result = json.loads(run(packer, "close", archive, prior, layers, store / "first",
                            "--base-metadata", metadata))
    assert result["outcome"] == "unchanged", result
    (store / "current").symlink_to("first")


@contextmanager
def generation(root, binary, label):
    lower = root / "lower"
    lower.mkdir(exist_ok=True)
    logfile = root / f"{label}.log"
    with logfile.open("wb") as log:
        process = subprocess.Popen([binary, "--generation", root / "store/current", lower,
                                    root / f"{label}.sock", "--no-open"], stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 10
        while not os.path.ismount(lower):
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(logfile.read_text())
            time.sleep(0.01)
        current = json.loads((root / "store/current/reopen.json").read_text())
        with ExitStack() as overlays:
            assert os.statvfs(lower).f_flag & os.ST_RDONLY
            for index in range(2):
                fixture["overlay"](overlays, Path(current["layers"]), root / f"view-{index:02}/target",
                                   lower, index)
            yield current
    finally:
        if os.path.ismount(lower):
            run("umount", lower)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    assert process.returncode == 0
    assert not any(os.path.ismount(root / f"view-{index:02}/target") for index in range(2))


def app(root, tools, mode, label):
    stopping = False

    def request_stop(_signal, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, request_stop)
    with generation(root, tools / "anton-checkpoint-mount", label) as current:
        first, second = (root / f"view-{index:02}/target" for index in range(2))
        if mode == "native":
            (first / "new-native").write_bytes(b"native upper payload")
            os.symlink("new-native", first / "native-link")
        elif mode in ("edit", "edit-held"):
            with (first / MODE).open("r+b") as file:
                original = file.read(1)[0]
                file.seek(0)
                file.write(bytes([original ^ 1]))
                file.flush()
                os.fsync(file.fileno())

        previous = json.loads((root / "base-report.json").read_text())["successor"]["sha256"]
        assert digest(first / PRIOR) == previous
        data = dict(first_sha256=digest(first / MODE), sibling_sha256=digest(second / MODE),
                    predecessor_sha256=previous, generation_outcome=current["outcome"],
                    native_payload=(first / "native-link").read_text() if (first / "native-link").exists() else None)
        ready = root / f"{label}.ready"
        stage = ready.with_suffix(".stage")
        stage.write_text(json.dumps(data))
        stage.rename(ready)
        while not stopping:
            time.sleep(0.02)
    if mode == "edit-held":
        # Give the independent test parent a deterministic slot after the daemon has dropped its lease.
        (root / f"{label}.detached").touch()
        wait_for(root / f"{label}.holder-ready", 10)
    (root / f"{label}.quiescent").write_text(str(time.monotonic_ns()))


def hook(root, tools, label):
    marker = root / f"{label}.quiescent"
    status = os.getenv("SERVICE_RESULT")
    result = dict(service_result=status, exit_code=os.getenv("EXIT_CODE"),
                  exit_status=os.getenv("EXIT_STATUS"), orderly_marker_present=marker.exists(),
                  post_start_ns=time.monotonic_ns())
    if status == "success" and marker.is_file():
        result["quiesced_ns"] = int(marker.read_text())
        assert result["quiesced_ns"] <= result["post_start_ns"]
        run_result = subprocess.run([tools / "anton-checkpoint", "advance", root / "store"],
                                    capture_output=True, text=True, timeout=20)
        result["advance_exit_code"] = run_result.returncode
        # A nonzero close result defers compaction and preserves current.
        if run_result.returncode:
            result["advance_outcome"] = "deferred"
            result["advance_diagnostic"] = run_result.stderr.replace(str(root), "<scratch>").strip()
        else:
            result["advance_outcome"] = json.loads(run_result.stdout)["outcome"]
    (root / f"{label}.post").write_text(json.dumps(result))


@contextmanager
def service(root, tools, mode, label, enable_hook, after_detach=None):
    unit = "anton-close-proof-" + uuid.uuid4().hex + ".service"
    properties = ["--property=Type=exec", "--property=KillMode=mixed", "--property=TimeoutStopSec=20s"]
    if enable_hook:
        hook_command = shlex.join(os.fspath(value) for value in private("--hook", root, tools, label))
        properties.append(f"--property=ExecStopPost={hook_command}")
    run("systemd-run", "--user", "--quiet", "--collect", "--unit", unit, *properties, "--",
        *private("--app", root, tools, mode, label))
    try:
        ready = root / f"{label}.ready"
        try:
            wait_for(ready, 15)
        except TimeoutError:
            logs = run("journalctl", "--user", "--unit", unit, "-n", "30", "--no-pager")
            raise RuntimeError(logs.replace(str(root), "<scratch>"))
        active = run("systemctl", "--user", "show", unit, "--property=ActiveState", "--value")
        assert active == "active"
        yield json.loads(ready.read_text())
    finally:
        if after_detach is None:
            run("systemctl", "--user", "stop", unit)
        else:
            with subprocess.Popen(["systemctl", "--user", "stop", unit],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as stop:
                try:
                    wait_for(root / f"{label}.detached", 8)
                    after_detach()
                finally:
                    (root / f"{label}.holder-ready").touch()
                    _, stderr = stop.communicate(timeout=20)
                assert stop.returncode == 0, stderr
        deadline = time.monotonic() + 5
        while True:
            load = run("systemctl", "--user", "show", unit, "--property=LoadState", "--value")
            if load == "not-found":
                break
            assert time.monotonic() < deadline
            time.sleep(0.02)


def case(root, tools, name):
    root.mkdir(mode=0o700)
    fixture["fixture"](root, tools)
    run(*private("--seed", root, tools))
    store = root / "store"
    original = (store / "current").readlink()
    immutable = {path: digest(path) for path in (
        root / "base.anton", root / "base-metadata", root / "prior.side", store / "first/reopen.json")}
    with ExitStack() as hold:
        def take_layer_lock():
            fd = os.open(root / "initial-layers", os.O_RDONLY | os.O_DIRECTORY)
            hold.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        mode = {"unsupported": "native", "held-lease": "edit-held", "supported": "edit"}[name]
        lock = take_layer_lock if name == "held-lease" else None
        with service(root, tools, mode, "app", enable_hook=True, after_detach=lock) as first:
            assert not (root / "app.post").exists() and (store / "current").readlink() == original
            if lock is not None:
                active = os.open(root / "initial-layers", os.O_RDONLY | os.O_DIRECTORY)
                try:
                    try:
                        fcntl.flock(active, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError as error:
                        assert error.errno in (errno.EAGAIN, errno.EWOULDBLOCK)
                    else:
                        raise AssertionError("the mounted generation did not exclude another layer lock")
                finally:
                    os.close(active)
    post = json.loads((root / "app.post").read_text())
    assert post["service_result"] == "success" and post["orderly_marker_present"]
    assert post["exit_code"] == "exited" and post["exit_status"] == "0"
    new = (store / "current").readlink()
    saved = json.loads((store / "current/reopen.json").read_text())
    if name == "supported":
        assert post["advance_outcome"] == "checkpointed" and new != original and saved["outcome"] == "checkpointed"
        assert Path(saved["layers"]) != root / "initial-layers"
        assert not any(path.is_file() for path in Path(saved["layers"]).rglob("*"))
    elif name == "unsupported":
        assert post["advance_outcome"] == "retained" and new == original
        assert (root / "initial-layers/upper-00/native-link").is_symlink()
    else:
        assert post["advance_outcome"] == "deferred" and new == original
        assert "lock" in post["advance_diagnostic"].lower()
        assert (root / "initial-layers/upper-00" / MODE).is_file()

    with service(root, tools, "verify", "restart", enable_hook=False) as restored:
        for field in ("first_sha256", "sibling_sha256", "predecessor_sha256", "native_payload"):
            assert restored[field] == first[field]
    assert {path: digest(path) for path in immutable} == immutable
    return dict(saved_outcome=saved["outcome"], current_advanced=new != original, post_stop=post,
                restart=restored, payload_verified=True, transient_units_collected=True,
                active_mount_excluded_second_layer_lock=True if name == "held-lease" else None,
                external_layer_lock_acquired_after_detach=True if name == "held-lease" else None,
                old_archive_and_receipt_unchanged=True)


def main():
    if len(sys.argv) >= 4 and sys.argv[1] in ("--seed", "--app", "--hook"):
        action = {"--seed": seed, "--app": app, "--hook": hook}[sys.argv[1]]
        action(Path(sys.argv[2]), Path(sys.argv[3]), *sys.argv[4:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bin-dir", "scratch", "output"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve(), required=True)
    args = parser.parse_args()
    assert not args.output.exists()
    run("systemctl", "--user", "show", "--property=Version", "--value")
    with tempfile.TemporaryDirectory(prefix="anton-systemd-", dir=args.scratch) as temporary:
        scratch = Path(temporary)
        tools = scratch / "bin"
        tools.mkdir()
        names = ("anton-archive", "anton-checkpoint", "anton-checkpoint-mount")
        for name in names:
            shutil.copy2(args.bin_dir / name, tools / name)
        identities = {name: digest(tools / name) for name in names}
        results = {label: case(scratch / label, tools, label)
                   for label in ("supported", "unsupported", "held-lease")}
    report = dict(state="complete", systemd=run("systemd-run", "--version").splitlines()[0],
                  kernel=os.uname().release, scratch_removed=not scratch.exists(), results=results,
                  runner_sha256=digest(SCRIPT),
                  binary_sha256=identities)
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
