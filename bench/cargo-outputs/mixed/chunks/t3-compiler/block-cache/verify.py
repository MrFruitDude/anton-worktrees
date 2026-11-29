"""Compare optional archive decoder reuse through a packaged T3 terminal."""
import argparse
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
BACKGROUND = HERE.parent / "background"
sys.path.insert(0, str(BACKGROUND))
HARNESS = runpy.run_path(str(BACKGROUND / "verify.py"))
CAPACITY = HARNESS["CAPACITY"]
FIXTURE = HARNESS["FIXTURE"]
COMPILER = HARNESS["COMPILER"]
MOUNT = HARNESS["MOUNT"]
T3 = HARNESS["BENCH"]
MODE_ORDER = (("off", "on"), ("on", "off")) * 2
TREES = (0, 3, 10, 11)
BUDGET = 8 << 20
GAUGES = {"cache_charge", "cache_high_water", "cache_entries"}


def run(*args, **kwargs):
    return subprocess.check_output(args, timeout=75, text=True, **kwargs).strip()


def ms(start):
    return (time.monotonic_ns() - start) / 1e6


def differences(before, after):
    assert before.keys() == after.keys()
    values = {key: after[key] - value for key, value in before.items() if key not in GAUGES}
    assert all(delta >= 0 for delta in values.values())
    return values


def daemon(pid):
    proc = Path(f"/proc/{pid}")
    fields = (proc / "stat").read_text().rpartition(") ")[2].split()
    io = dict(line.split(":") for line in (proc / "io").read_text().splitlines())
    status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
    return dict(cpu_ticks=int(fields[11]) + int(fields[12]),
                read_syscall_bytes=int(io["rchar"]), storage_read_bytes=int(io["read_bytes"]),
                peak_rss_kib=int(status["VmHWM"].split()[0]),
                rss_kib=int(status["VmRSS"].split()[0]))


def daemon_delta(before, after):
    return {key: value - before[key] for key, value in after.items() if not key.endswith("_kib")}


@contextmanager
def lower_mount(args, root, sidecar, mode, collect=True):
    lower, sock = root / "lower", root / "stats"
    lower.mkdir()
    command = [args.mount_binary, args.archive, sidecar, lower, sock, "--no-open"]
    if mode == "on":
        command.append("--block-cache")
    if collect and args.decode_stats_flag:
        command.append("--decode-stats")
    started = time.monotonic_ns()
    with (root / "mount.log").open("wb") as logs:
        process = subprocess.Popen(command, stdout=logs, stderr=logs)
        try:
            timeout = time.monotonic() + 15
            while not os.path.ismount(lower):
                assert process.poll() is None and time.monotonic() < timeout
                time.sleep(.005)
            yield lower, sock, process.pid, ms(started)
        finally:
            if os.path.ismount(lower):
                run("umount", lower)
            if process.poll() is None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=5)
    assert not os.path.ismount(lower)


def overlay(root, lower, by_index):
    resources = ExitStack()
    try:
        for index, tree in by_index.items():
            upper, work = root / f"upper-{index:02}", root / f"work-{index:02}"
            upper.mkdir()
            work.mkdir()
            reference = lower / f"tree-{index:02}/target"
            options = f"lowerdir={reference},upperdir={upper},workdir={work},userxattr,index=off"
            run("mount", "-t", "overlay", "overlay", "-o", options, tree / "target")
            resources.callback(run, "umount", tree / "target")
    except BaseException:
        resources.close()
        raise
    return resources


def verify_payload(by_index, layers, lower, rows, relative, sha):
    assert not any(path.is_file() for path in layers.glob("upper-*/**/*"))
    for index, rel, artifact, _ in rows:
        assert CAPACITY.digest(by_index[index] / rel) == artifact["sha256"]
    selected, *siblings = by_index
    edited = by_index[selected] / relative
    with edited.open("r+b") as handle:
        first = handle.read(1)
        handle.seek(0)
        handle.write(bytes([first[0] ^ 1]))
        handle.flush()
        os.fsync(handle.fileno())
    assert CAPACITY.digest(edited) != sha
    for index in by_index:
        assert CAPACITY.digest(lower / f"tree-{index:02}" / relative) == sha
    assert all(CAPACITY.digest(by_index[index] / relative) == sha for index in siblings)
    assert sum(path.is_file() for path in layers.glob("upper-*/**/*")) == 1
    assert all(run("git", "-C", tree, "status", "--porcelain=v1") == "" for tree in by_index.values())
    return dict(payload_hashes=len(rows), clean_git_worktrees=len(by_index), private_copy_up=True)


def trial(args, root, mode, order, rows, selected, sidecar):
    relative, expected = selected
    root.mkdir()
    with T3["profile"](args, root, 0) as (trees, env, rpc, t3_state):
        by_index = dict(zip(TREES, trees, strict=True))
        layers = root / "layers"
        layers.mkdir()
        with lower_mount(args, root, sidecar, mode) as (lower, sock, pid, started):
            with overlay(layers, lower, by_index):
                merged_nodes = {(path.stat().st_dev, path.stat().st_ino)
                                for path in (tree / relative for tree in trees)}
                lower_nodes = {(path.stat().st_dev, path.stat().st_ino)
                               for path in (lower / f"tree-{i:02}" / relative for i in TREES)}
                assert len(merged_nodes) == len(lower_nodes) == 4
                first_stats = stats = MOUNT.telemetry(sock)
                assert not any(stats.values())
                first_daemon = daemon(pid)
                before = first_daemon
                samples = []
                for index in order:
                    tree = by_index[index]
                    context = rpc | {"threadId": f"fixture-{TREES.index(index)}"}
                    terminal = HARNESS["t3_compile"](args, root, tree, relative, context, env)
                    after = daemon(pid)
                    updated = MOUNT.telemetry(sock)
                    change = differences(stats, updated)
                    assert change["decode_errors"] == 0 and change["bytes"] > 0
                    assert updated["cache_charge"] <= BUDGET and updated["cache_high_water"] <= BUDGET
                    samples.append(dict(tree=index, terminal=terminal, daemon_delta=daemon_delta(before, after),
                                        daemon_memory_kib={key: val for key, val in after.items() if key.endswith("_kib")},
                                        counters=change,
                                        cache_state={key: updated[key] for key in sorted(GAUGES)}))
                    before, stats = after, updated
                holdings = verify_payload(by_index, layers, lower, rows, relative, expected["sha256"])
                final = MOUNT.telemetry(sock)
                assert final["decode_errors"] == 0 and final["cache_high_water"] <= BUDGET
                if mode == "on":
                    assert stats["cache_high_water"] > 0
                else:
                    assert not stats["cache_hits"] and not stats["cache_high_water"]
    return dict(mode=mode, t3=t3_state, fuse_start_ms=started, samples=samples,
                decoder_and_fuse_totals=differences(first_stats, stats),
                daemon_totals=daemon_delta(first_daemon, before),
                daemon_peak_rss_before_builds_kib=first_daemon["peak_rss_kib"],
                daemon_peak_rss_through_builds_kib=before["peak_rss_kib"],
                verification_decoder_cache_evictions=final["cache_evictions"]-stats["cache_evictions"],
                distinct_lower_inodes=4, distinct_overlay_inodes=4, clean_unmount=True, **holdings)


def inputs(inventory):
    all_rows, expected, _, _ = COMPILER["inventory_rows"](inventory)
    rows = [row for row in all_rows if row[0] in TREES]
    expected = [entry for entry in expected if int(entry["path"][5:7]) in TREES]
    library = [(i, rel, artifact) for i, rel, artifact, _ in rows
               if rel.startswith("target/release/deps/libzerocopy-") and rel.endswith(".rlib")]
    assert [row[0] for row in library] == list(TREES) and len({row[1] for row in library}) == 1
    assert len({row[2]["sha256"] for row in library}) == 1
    _, relative, record = library[0]
    assert not any(entry["path"].endswith(relative) for entry in expected)
    return rows, expected, (relative, record)


def compatibility(args, lab, sidecar, selected):
    relative, record = selected
    fields = {"opens", "reads", "bytes", "decode_errors"}
    receipts = {}
    for mode in ("off", "on"):
        root = lab / f"schema-{mode}"
        root.mkdir()
        with lower_mount(args, root, sidecar, mode, collect=False) as (lower, sock, _, _):
            assert set(MOUNT.telemetry(sock)) == fields
            for index in TREES[:2]:
                file = lower / f"tree-{index:02}" / relative
                assert CAPACITY.digest(file) == record["sha256"]
            stats = MOUNT.telemetry(sock)
            assert set(stats) == fields and stats["decode_errors"] == 0
        receipts[mode] = stats
    duplicate = subprocess.run(
        [args.mount_binary, args.archive, sidecar, lab, lab / "unused",
         "--block-cache", "--block-cache"], capture_output=True, text=True, timeout=3)
    assert duplicate.returncode and "unknown or repeated option" in duplicate.stderr
    return dict(plain_telemetry=receipts, duplicate_cache_flag_rejected=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("t3", "inventory", "archive", "tool", "mount-binary", "rustc", "scratch", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve(strict=name != "output"))
    if args.output.exists():
        parser.error("choose a new output")
    current = [os.readlink(f"/proc/self/ns/{name}") for name in ("user", "mnt", "net")]
    parent = os.environ.get("ANTON_BLOCK_EXPERIMENT_NS")
    if not parent:
        env = os.environ | {"ANTON_BLOCK_EXPERIMENT_NS": ",".join(current)}
        os.execvpe("unshare", ["unshare", "-Urnm", "--propagation", "private", "--",
                              sys.executable, "-B", *sys.argv], env)
    assert all(a != b for a, b in zip(current, parent.split(","), strict=True))
    run("ip", "link", "set", "lo", "up")
    assert [line.split()[0] for line in run("ip", "-br", "link").splitlines()] == ["lo"]
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    rows, changes, selected = inputs(args.inventory)
    usage = subprocess.run([args.mount_binary], capture_output=True, text=True, timeout=3)
    assert usage.returncode and "--block-cache" in usage.stderr
    args.decode_stats_flag = "--decode-stats" in usage.stderr
    r = dict(state="running", kernel=os.uname().release, t3=run(args.t3, "--version"),
             filesystem=COMPILER["filesystem"](args.scratch), tick_hz=os.sysconf("SC_CLK_TCK"),
             decode_stats_flag=args.decode_stats_flag,
             cache_budget_bytes=BUDGET, selected=dict(path=selected[0], **selected[1]),
             sha256={name: CAPACITY.digest(getattr(args, name)) for name in
                     ("t3", "inventory", "archive", "tool", "mount_binary", "rustc")},
             loopback_only=True, pairs=[])
    assert r["sha256"]["archive"] == FIXTURE.replacement.BASE
    assert r["sha256"]["inventory"] == FIXTURE.replacement.INVENTORY

    def save():
        temporary = args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(r, indent=2) + "\n")
        temporary.replace(args.output)

    save()
    try:
        with tempfile.TemporaryDirectory(prefix="br-", dir=args.scratch) as temp:
            lab = Path(temp)
            sidecar, info = FIXTURE.stage_checkpoint(args, lab, rows, changes)
            r["checkpoint"] = {key: info[key] for key in ("files", "sha256", "setup_wall_ms")}
            if args.decode_stats_flag:
                r["compatibility"] = compatibility(args, lab, sidecar, selected)
                save()
            for i, modes in enumerate(MODE_ORDER):
                order = TREES[i:] + TREES[:i]
                pair = dict(number=i+1, tree_order=order, arms=[])
                r["pairs"].append(pair)
                pair_root = lab / f"pair-{i}"
                pair_root.mkdir()
                for mode in modes:
                    answer = trial(args, pair_root / mode, mode, order, rows, selected, sidecar)
                    pair["arms"].append(answer)
                    print(i+1, mode, answer["decoder_and_fuse_totals"], flush=True)
                    save()
                hashes = {sample["terminal"]["samples"][0]["executable_sha256"]
                          for arm in pair["arms"] for sample in arm["samples"]}
                assert len(hashes) == 1
        r.update(state="complete", scratch_removed=not lab.exists())
        save()
    except BaseException as error:
        r.update(state="failed", error_type=type(error).__name__)
        save()
        raise


if __name__ == "__main__":
    main()
