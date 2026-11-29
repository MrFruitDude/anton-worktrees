"""Exercise packaged T3 and native artifact reads with matching Cargo target bytes."""
import argparse
from collections import Counter
from contextlib import ExitStack
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
CHUNKS = HERE.parent
BENCH = HERE.parents[3]
sys.path[:0] = [str(path) for path in (
    BENCH, CHUNKS / "capacity", CHUNKS / "recorded-replacements", CHUNKS / "upper-checkpoint")]
import compare as capacity
import mount_compare as replacement
import mount_replay
import thread_open
import thread_open_holdout as holdout

ORDER = ("stock", "checkpoint", "checkpoint", "stock")
IN_OPEN, IN_ACCESS, IN_Q_OVERFLOW, IN_ISDIR = 0x20, 0x01, 0x4000, 0x40000000
LIBC = ctypes.CDLL(None, use_errno=True)
EVENT = struct.Struct("iIII")


def invoke(*args, **kwargs):
    return subprocess.check_output(args, timeout=60, text=True, **kwargs).strip()


def clock_ms():
    return time.monotonic_ns() / 1e6


def stats(values):
    data = sorted(values)
    return dict(median=statistics.median(data), p95=data[(95 * len(data) + 99) // 100 - 1])


class Watch:
    def __init__(self, files):
        self.fd = LIBC.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1")
        self.watches = {}
        try:
            per_directory = {}
            for path in files:
                per_directory.setdefault(path.parent, set()).add(os.fsencode(path.name))
            for directory, names in per_directory.items():
                number = LIBC.inotify_add_watch(self.fd, os.fsencode(directory), IN_OPEN | IN_ACCESS)
                if number < 0:
                    raise OSError(ctypes.get_errno(), "inotify_add_watch")
                self.watches[number] = names
        except BaseException:
            self.close()
            raise

    def close(self):
        os.close(self.fd)

    def drain(self):
        total = Counter(open=0, access=0)
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return dict(total)
            offset = 0
            while offset < len(data):
                wd, mask, _, size = EVENT.unpack_from(data, offset)
                offset += EVENT.size
                name = data[offset:offset + size].rstrip(b"\0")
                offset += size
                assert not mask & IN_Q_OVERFLOW
                if mask & IN_ISDIR or name not in self.watches.get(wd, ()):
                    continue
                total["open"] += bool(mask & IN_OPEN)
                total["access"] += bool(mask & IN_ACCESS)


def plan(inventory):
    groups = json.loads(inventory.read_text())["groups"]
    replacements, _ = replacement.derive(groups)
    expected, rows = [], []
    samples = {}
    for i, group in enumerate(groups[:4]):
        for relative, prior in sorted(group["files"].items()):
            donor = replacements.get((i, relative), i)
            current = groups[donor]["files"][relative]
            source = Path(groups[donor]["root"]) / relative
            row = (i, relative, current, source)
            rows.append(row)
            if i != donor:
                expected.append(dict(path=f"tree-{i:02}/{relative}", before=prior["sha256"],
                                     after=current["sha256"], bytes=current["bytes"]))
            if relative.endswith(".rlib") and current["bytes"] >= 8192:
                if i not in samples or (i != donor and samples[i][1] == samples[i][2]):
                    samples[i] = (row, i, donor)
    assert len(samples) == 4 and expected
    return rows, expected, [item[0] for item in samples.values()]


def stage_checkpoint(args, root, rows, expected):
    expected_path = root / "expected.json"
    expected_path.write_text(json.dumps(expected))
    objects = {entry["path"] for entry in expected}
    layers = root / "capture"
    layers.mkdir()
    started = clock_ms()
    for i, relative, record, source in rows:
        if f"tree-{i:02}/{relative}" not in objects:
            continue
        dest = layers / f"upper-{i:02}" / Path(relative).relative_to("target")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with replacement.read_input(source) as handle, dest.open("xb") as out:
            shutil.copyfileobj(handle, out)
        assert holdout.sha(dest) == record["sha256"]
    sidecar = root / "replacement.side"
    result = json.loads(invoke(args.tool, "pack", args.archive, layers, expected_path, sidecar))
    assert result["files"] == len(expected)
    result.update(setup_wall_ms=clock_ms() - started, sha256=holdout.sha(sidecar))
    shutil.rmtree(layers)
    return sidecar, result


def build_fixture(repo, count, size, path):
    thread_open.fixture(repo, count, size, path)
    (repo / ".gitignore").write_text("/target/\n")
    env = {"HOME": str(repo.parent / "fixture-home"), "PATH": path,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    invoke("git", "-C", repo, "add", ".gitignore", env=env)
    invoke("git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=bench@example.invalid",
           "commit", "--amend", "--no-edit", env=env)


def serve(command, log, cwd, env):
    return thread_open.service(command, log, cwd, {**env, "SHELL": "/bin/bash",
                                                   "TMPDIR": str(cwd.parent / "tmp")})


def nav(args, root, env, url, credential, rounds, arm, rows, samples, sidecar):
    tree_dir = root / "profile" / "worktrees" / "fixture"
    by_branch = {invoke("git", "-C", tree, "branch", "--show-current", env=env): tree
                 for tree in tree_dir.iterdir()}
    trees = [by_branch[f"bench-{i}"] for i in range(4)]
    paths = [tree / relative for i, relative, _, _ in rows for tree in [trees[i]]]
    record = {}
    started = clock_ms()
    with ExitStack() as resources:
        if arm == "checkpoint":
            layers = root / "layers"
            layers.mkdir()
            for tree in trees:
                (tree / "target").mkdir()
            lower, telemetry = root / "lower", root / "stats"
            lower.mkdir()
            resources.enter_context(replacement.lower_mount(capacity, args.mount_binary,
                                    args.archive, sidecar, lower, telemetry))
            record["fuse_start_ms"] = clock_ms() - started
            overlay_started = clock_ms()
            resources.enter_context(capacity.connect(layers, trees, lower))
            record["overlay_attach_ms"] = clock_ms() - overlay_started
        else:
            for (i, relative, _, source), dest in zip(rows, paths):
                dest.parent.mkdir(parents=True, exist_ok=True)
                with replacement.read_input(source) as handle, dest.open("xb") as out:
                    shutil.copyfileobj(handle, out, length=1 << 20)
        record["setup_ms"] = clock_ms() - started
        assert all(invoke("git", "-C", tree, "check-ignore", "target/", env=env) == "target/"
                   for tree in trees)
        watch = Watch(paths)
        resources.callback(watch.close)
        assert watch.drain() == dict(open=0, access=0)
        if arm == "checkpoint":
            before = mount_replay.telemetry(telemetry)
        started_browser = clock_ms()
        cold, warm = thread_open.browser(args, root, {**env, "TMPDIR": str(root / "tmp")},
                                         url, credential, rounds)
        record["browser_wall_ms"] = clock_ms() - started_browser
        record["navigation_artifact_events"] = watch.drain()
        if arm == "checkpoint":
            after = mount_replay.telemetry(telemetry)
            record["navigation_fuse_delta"] = {key: after[key] - before[key] for key in after}
            assert after["decode_errors"] == 0
        measured = []
        for i, relative, expected, source in samples:
            path = trees[i] / relative
            count, offset = 4096, 4096 - 17

            def read():
                start = clock_ms()
                fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
                try:
                    obtained = os.pread(fd, count, offset)
                finally:
                    os.close(fd)
                return (clock_ms() - start) * 1000, obtained

            if arm == "checkpoint":
                before_read = mount_replay.telemetry(telemetry)
            first, check = read()
            if arm == "checkpoint":
                after_read = mount_replay.telemetry(telemetry)
            delay = []
            for _ in range(32):
                elapsed, data = read()
                assert data == check
                delay.append(elapsed)
            with replacement.read_input(source) as control:
                control.seek(offset)
                assert control.read(count) == check and len(check) == count
            measured.append(dict(tree=i, artifact_bytes=expected["bytes"], sha256=expected["sha256"],
                                 first_us=first, warm_us=stats(delay), warm_samples_us=delay))
            if arm == "checkpoint":
                measured[-1]["first_fuse_delta"] = {key: after_read[key] - before_read[key]
                                                     for key in after_read}
        record["artifact_read_events"] = watch.drain()
        assert record["artifact_read_events"]["open"] and record["artifact_read_events"]["access"]
        record["artifact_reads"] = measured
        for (_, _, expected, _), path in zip(rows, paths):
            assert holdout.sha(path) == expected["sha256"], "artifact hash mismatch"
        record["payload_hashes_checked"] = len(paths)
        if arm == "checkpoint":
            assert mount_replay.telemetry(telemetry)["decode_errors"] == 0
            assert not any(path.is_file() for path in layers.glob("upper-*/**/*"))
        record["git_worktrees_clean"] = sum(
            not invoke("git", "-C", tree, "status", "--porcelain", env=env) for tree in trees)
        assert record["git_worktrees_clean"] == 4
    for segment in (cold, warm):
        for row in segment:
            assert row["href"].split("?", 1)[0].endswith(f"/fixture-{row['thread']}")
            row["href"] = f"/fixture-{row['thread']}"
    args.measurement = record
    return cold, warm


def wait_t3(url, process):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("packaged T3 exited during startup")
        try:
            return thread_open.http(url)
        except OSError:
            time.sleep(.2)
    raise TimeoutError("packaged T3 startup")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "inventory", "archive", "tool", "mount-binary", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--scratch", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--chromium", default=shutil.which("chromium"))
    args = parser.parse_args()
    if not args.chromium:
        parser.error("provide a Chromium executable using --chromium")
    args.output = args.output.absolute()
    for name in ("t3", "inventory", "archive", "tool", "mount_binary"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    if args.output.exists():
        parser.error("output file already exists")
    namespace = os.environ.get("ANTON_STUDY_NAMESPACES")
    current = ",".join(os.readlink(f"/proc/self/ns/{key}") for key in ("user", "mnt", "net"))
    if namespace is None:
        os.environ["ANTON_STUDY_NAMESPACES"] = current
        os.execvp("unshare", ["unshare", "--user", "--map-root-user", "--mount", "--net",
                              "--propagation", "private", "--", sys.executable, "-B", *sys.argv])
    assert all(old != new for old, new in zip(namespace.split(","), current.split(",")))
    invoke("mount", "--make-rprivate", "/")
    invoke("ip", "link", "set", "lo", "up")
    assert [x.split()[0] for x in invoke("ip", "-br", "link").splitlines()] == ["lo"]
    rdir = args.scratch.resolve(strict=True)
    rows, expected, samples = plan(args.inventory)
    assert holdout.sha(args.archive) == replacement.BASE
    assert holdout.sha(args.inventory) == replacement.INVENTORY
    args.chromedriver = "/usr/bin/chromedriver"
    args.node = "/usr/bin/node"
    args.path = "/usr/bin:/bin"
    args.messages = 80
    args.rounds = 12
    run = dict(state="running", order=ORDER, traversal_scope="four actual Cargo targets", runs=[],
               kernel=platform.release(), filesystem=invoke("findmnt", "-T", rdir, "-n", "-o", "FSTYPE"),
               private_namespaces=["user", "mount", "network"], network_interfaces=["lo"],
               t3=invoke(args.t3, "--version", env={"PATH": args.path}),
               t3_sha256=holdout.sha(args.t3), chromium=invoke(args.chromium, "--version"),
               driver=invoke(args.chromedriver, "--version"), messages_per_thread=args.messages,
               archive_sha256=replacement.BASE, inventory_sha256=replacement.INVENTORY,
               mount_sha256=holdout.sha(args.mount_binary),
               files=len(rows), logical_bytes=sum(row[2]["bytes"] for row in rows),
               recorded_replaced_files=len(expected))

    def save():
        temp = args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(run, indent=2) + "\n")
        temp.replace(args.output)

    def preserve(index, arm, error):
        # Exceptions may carry a disposable pairing credential or host path.
        run.update(state="failed", failed_trial=index, arm=arm, error_type=type(error).__name__)
        save()

    save()
    index, arm = 0, "prepare"
    try:
        with tempfile.TemporaryDirectory(prefix="abt3-", dir=rdir) as lab:
            root = Path(lab)
            sidecar, run["checkpoint_preparation"] = stage_checkpoint(args, root, rows, expected)
            save()
            for index, arm in enumerate(ORDER, 1):
                with tempfile.TemporaryDirectory(prefix=f"run{index}-", dir=root) as temporary:
                    trial_root = Path(temporary)
                    (trial_root / "tmp").mkdir()
                    bind_browser = lambda *values: nav(*values, arm, rows, samples, sidecar)
                    with (patch.object(holdout, "fixture", build_fixture),
                          patch.object(holdout, "wait", wait_t3),
                          patch.object(holdout, "service", serve),
                          patch.object(holdout, "browser", bind_browser)):
                        results = holdout.trial(args, trial_root, "stock")
                    assert results["version"] == run["t3"].removeprefix("t3 v")
                    result = args.measurement | dict(index=index, arm=arm,
                        t3_reopen_ms=results["startup_ms"], initial_navigation=results["cold"],
                        warm_navigation=results["warm"],
                        initial_navigation_ms=stats([x["ms"] for x in results["cold"]]),
                        warm_navigation_ms=stats([x["ms"] for x in results["warm"]]),
                        worktree_create_ms=[stage["ms"] for stage in results["creates"]])
                result["profile_removed"] = not trial_root.exists()
                run["runs"].append(result)
                save()
                print(index, arm, result["navigation_artifact_events"], result["warm_navigation_ms"],
                      flush=True)
        run["state"] = "complete"
        run["scratch_removed"] = not root.exists()
        save()
    except BaseException as error:
        preserve(index, arm, error)
        raise


if __name__ == "__main__":
    main()
