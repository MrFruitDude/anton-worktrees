"""Linux background-only comparison. Runs solely inside disposable device_io KVM images."""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
from unittest.mock import patch

import device_io as dio
import worktree_io

ROOT = Path("/fixture")
STATE = ROOT / "state"
CORPUS = Path("/corpus")
UNIT = "strata-worktrees.service"
PASSES = 4
CORPUS_SHA = "b19268be6b6f1556b47a9dd834272e167d3a75740cdcd283cf3812edffe3930f"
ENV = dict(PATH="/usr/bin:/bin", HOME="/fixture/home", STRATA_HOME=str(STATE),
           LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
           XDG_RUNTIME_DIR="/run/bench-user",
           GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")


def check(*argv):
    p = subprocess.run(argv, capture_output=True, env=ENV, text=True)
    if p.returncode:
        raise RuntimeError(f"{argv!r}: {p.returncode}: {p.stderr}")
    return p.stdout


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(root, archive):
    """Extend the original VM root with systemd and a public release corpus."""
    for source in ("/usr/lib/systemd/systemd", "/usr/lib/systemd/systemd-executor",
                   "/usr/bin/systemctl", "/usr/lib/libmount.so.1", "/usr/lib/libacl.so.1", "/usr/lib/libcap.so.2"):
        dio.stage_binary(root, source)
    shutil.copy2(__file__, root / "bench")

    def write(path, data):
        dest = root / path.lstrip("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(data)

    write("/etc/os-release", 'NAME="Anton benchmark guest"\nID=bench\n')
    write("/etc/machine-id", "3f32ab33b067479192fbb11331bdfa75\n")
    write("/etc/passwd", "root:x:0:0:root:/:/bin/sh\nbench:x:1000:1000::/fixture/home:/bin/sh\n")
    write("/etc/group", "root:x:0:\nbench:x:1000:\n")
    write("/init", "#!/bin/sh\nexec /usr/lib/systemd/systemd --system --unit=bench.service\n")
    system = "/etc/systemd/system/"
    write(system + "bench.service", """[Unit]
Description=Isolated benchmark driver
DefaultDependencies=no
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /bench/background_device_io.py --guest
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS0
""")
    write(system + "bench-user.service", """[Unit]
Description=Private benchmark user manager
DefaultDependencies=no
[Service]
Type=notify
TimeoutStartSec=16
User=bench
Group=bench
Environment=XDG_RUNTIME_DIR=/run/bench-user
Environment=HOME=/fixture/home
RuntimeDirectory=bench-user
RuntimeDirectoryMode=0700
Delegate=yes
ExecStart=/usr/lib/systemd/systemd --user
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS0
""")
    for scope in ("system", "user"):
        for unit in ("basic.target", "sysinit.target", "sockets.target", "default.target",
                     "shutdown.target", "timers.target", "paths.target"):
            write(f"/etc/systemd/{scope}/{unit}", "[Unit]\nDescription=Fixture target\nDefaultDependencies=no\n")
    # Match the installed service's command, default budgets, UID, nice and I/O class.
    # Capture stdout on the system disk. Trigger passes explicitly to avoid 15-minute waits.
    write("/etc/systemd/user/" + UNIT, """[Unit]
Description=Strata Git worktree maintenance
[Service]
Type=oneshot
ExecStart=/usr/bin/strata-worktrees maintain
Environment=STRATA_HOME=/fixture/state PATH=/usr/bin:/bin
Nice=15
IOSchedulingClass=idle
CPUAccounting=yes
StandardOutput=truncate:/tmp/maintain.jsonl
StandardError=truncate:/tmp/maintain.stderr
""")
    with tarfile.open(archive, "r:xz") as files:
        for m in files:
            path = Path(m.name)
            if not m.isfile() or path.suffix not in {".c", ".h"}:
                continue
            rel = path.relative_to("git-2.47.2")
            if ".." in rel.parts:
                raise ValueError(rel)
            dest = root / "corpus" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with files.extractfile(m) as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)


def pilot_control(sample):
    probe = ROOT / "probe"
    data = random.Random(41).randbytes(1 << 20)
    before = sample()
    with probe.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    dio.flush(ROOT, True)
    written = sample()
    if probe.read_bytes() != data:
        raise ValueError("control mismatch")
    read = sample()
    probe.unlink()
    dio.flush(ROOT, True)
    result = dict(write=dio.delta(before, written), read=dio.delta(written, read))
    if not (result["write"]["write_bytes"] >= len(data) and result["write"]["write_ops"] and
            result["read"]["read_bytes"] >= len(data) and result["read"]["read_ops"]):
        raise ValueError(result)
    return result


def busy_cpu():
    ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:]))
    return sum(ticks[i] for i in (0, 1, 2, 5, 6)) / os.sysconf("SC_CLK_TCK")


def allocation():
    fs, = Path("/sys/fs/btrfs").glob("*-*-*-*-*")
    return {k: int((fs / "allocation" / k / "disk_used").read_text())
            for k in ("data", "metadata", "system")}


def trial(pair, arm):
    repo = ROOT / "source"
    targets = [ROOT / f"worktree-{i}" for i in range(4)]
    paths = sorted(p.relative_to(CORPUS) for p in CORPUS.rglob("*") if p.is_file())
    originals = {p: digest(CORPUS / p) for p in paths}
    rng = random.Random(73 + pair)
    edited = rng.sample(paths, len(targets))
    opened = rng.sample(paths, 12)
    sample = lambda: dio.linux_stats(Path("/sys/block/vdb/stat").read_text())
    control = pilot_control(sample)
    phases = {}
    snapshots = {}
    raw_start = sample()
    cpu_start = busy_cpu()
    start = time.monotonic()

    def phase(name, action):
        before = sample()
        cpu = busy_cpu()
        timer = time.monotonic()
        data, output = worktree_io.measure(action)
        dio.flush(ROOT, True)
        data.update(flushed_seconds=time.monotonic() - timer,
                    guest_busy_cpu_seconds=busy_cpu() - cpu,
                    block_io=dio.delta(before, sample()))
        phases.setdefault(name, []).append(data)
        return output

    def snap(name):
        snapshots[name] = allocation()

    def git(root, *args):
        return check("/usr/bin/git", "-C", root, *args)

    def prepare():
        shutil.copytree(CORPUS, repo)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.name", "Fixture")
        git(repo, "config", "user.email", "fixture@example.invalid")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "public Git source fixture")
        return git(repo, "rev-parse", "HEAD").strip()

    snap("empty")
    head = phase("prepare", prepare)
    snap("source")
    if arm == "strata":
        phase("register", lambda: check("/usr/bin/strata-worktrees", "register", repo))
    for i, target in enumerate(targets):
        phase("create", lambda: git(repo, "worktree", "add", "-b", f"task-{i}", target, "HEAD"))
        if phase("status_clean", lambda: git(target, "status", "--porcelain")):
            raise ValueError("new checkout dirty")
        def edit():
            with (target / edited[i]).open("ab") as f:
                f.write(f"\n/* private {i} */\n".encode())
        phase("edit", edit)
    snap("before_maintenance")
    reports = []
    for index in range(PASSES):
        phase("idle_wait", lambda: time.sleep(1))
        if arm == "strata":
            def maintain():
                check("systemctl", "--user", "start", UNIT)
                lines = Path("/tmp/maintain.jsonl").read_text().splitlines()
                if Path("/tmp/maintain.stderr").read_text().strip() or len(lines) != 1:
                    raise ValueError(f"invalid service output {lines}")
                report = json.loads(lines[0])
                if report.get("worktrees") != 5 or report["status"] not in {"limited", "idle", "complete"}:
                    raise ValueError(report)
                return report
            reports.append(phase("maintain", maintain))
        snap(f"after_slot_{index + 1}")
    if reports and (reports[-1]["limited"] or not sum(r["bytes_accepted"] for r in reports)):
        raise ValueError(f"background passes did not complete: {reports}")
    for i, target in enumerate(targets):
        output = phase("open", lambda: git(target, "rev-parse", "--show-toplevel", "HEAD"))
        if output.splitlines() != [str(target), head]:
            raise ValueError("warm open identity mismatch")
        phase("read", lambda: [(target / p).read_bytes() for p in opened])
        if phase("status_dirty", lambda: git(target, "status", "--porcelain")) != f" M {edited[i]}\n":
            raise ValueError("private edit not isolated")
    snap("final")
    raw_end = sample()
    total_cpu = busy_cpu() - cpu_start
    elapsed = time.monotonic() - start
    verified = []
    for i, target in enumerate([*targets, repo]):
        check_digest = hashlib.sha256()
        for p in paths:
            observed = digest(target / p)
            expected = originals[p]
            if i < len(targets) and p == edited[i]:
                expected = hashlib.sha256((CORPUS / p).read_bytes() +
                                          f"\n/* private {i} */\n".encode()).hexdigest()
            if observed != expected:
                raise ValueError(f"incorrect content {target}/{p}")
            check_digest.update(os.fsencode(p) + b"\0" + bytes.fromhex(observed))
        verified.append(check_digest.hexdigest())
    if git(repo, "status", "--porcelain"):
        raise ValueError("source became dirty")
    seed_trees = list(STATE.glob("seeds/**/tree"))
    if seed_trees:
        raise ValueError("unexpected seed tree")
    return dict(arm=arm, pair=pair, phases=phases, allocated=snapshots,
                counter_control=control, device="vdb", raw_start=raw_start, raw_end=raw_end,
                total_block_io=dio.delta(raw_start, raw_end), elapsed_seconds=elapsed,
                guest_busy_cpu_seconds=total_cpu, reports=reports, checkout_sha256=verified,
                file_count=len(paths), source_commit=head, payload_bytes=sum((CORPUS / p).stat().st_size for p in paths),
                edit_paths=list(map(str, edited)), read_paths=list(map(str, opened)),
                seed_tree_count=len(seed_trees))


def guest():
    if not Path("/strata-bench-vm").is_file() or "root=/dev/vda " not in Path("/proc/cmdline").read_text():
        raise RuntimeError("dedicated guest required")
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.mount(b"/dev/vdb", os.fsencode(ROOT), b"btrfs", ctypes.c_ulong(1024), None):
            raise OSError(ctypes.get_errno(), "mounting guest fixture")
        check("chattr", "+m", ROOT)
        os.chown(ROOT, 1000, 1000)
        for sub in ("home", "state"):
            (ROOT / sub).mkdir(mode=0o700)
            os.chown(ROOT / sub, 1000, 1000)
        os.chmod("/tmp", 0o1777)
        proc = subprocess.run(["systemctl", "start", "bench-user.service"], env=ENV,
                              capture_output=True, text=True, timeout=24)
        if proc.returncode:
            diag = subprocess.run(["systemctl", "status", "bench-user.service"],
                                  env=ENV, capture_output=True, text=True)
            raise RuntimeError(proc.stderr + diag.stdout + diag.stderr)
        p = subprocess.run([sys.executable, __file__, "--trial"], user=1000, group=1000,
                           extra_groups=[], env=ENV, capture_output=True, text=True)
        if p.returncode:
            raise RuntimeError(p.stderr)
        print("STRATARESULT " + p.stdout.strip(), flush=True)
    except Exception:
        traceback.print_exc()
        sys.stderr.flush()
    finally:
        ctypes.CDLL(None).reboot(0x4321fedc)


def host():
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("qemu", "bios-dir", "kernel", "source-archive", "binary", "corpus", "output"):
        p.add_argument("--" + opt, required=True, type=Path)
    p.add_argument("--parent", type=Path, default=Path("/tmp"))
    a = p.parse_args()
    if digest(a.corpus) != CORPUS_SHA:
        p.error("expected git-2.47.2.tar.xz from kernel.org")
    a.git = Path("/usr/bin/git")
    a.source_sha256 = digest(a.source_archive)
    a.files, a.bytes, a.worktrees, a.pairs, a.seed, a.idle = None, None, 4, 4, 73, 1
    original_disk, original_meta = dio.create_disk, dio.metadata

    def create_disk(path, size, *args):
        if path.name == "root.ext4":
            stage(Path(args[-1]), a.corpus)
        original_disk(path, size, *args)

    def metadata(args, method):
        result = original_meta(args, method)
        result.update(corpus_archive_sha256=CORPUS_SHA, corpus="git-2.47.2.tar.xz, all regular .c and .h",
                      passes=PASSES, scheduler="systemd --user oneshot, explicit starts at compressed intervals",
                      allocation="Btrfs sysfs disk_used data + metadata + system including profile replication",
                      runner_sha256=digest(Path(__file__)), device_io_sha256=digest(Path(dio.__file__)),
                      worktree_io_sha256=digest(Path(worktree_io.__file__)))
        return result
    with patch.object(dio, "create_disk", create_disk), patch.object(dio, "metadata", metadata):
        dio.linux_host(a)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        if not Path("/strata-bench-vm").is_file() or os.getuid() != 1000:
            raise RuntimeError("dedicated unprivileged guest required")
        args = dict(x.split("=", 1) for x in Path("/proc/cmdline").read_text().split() if "=" in x)
        print(json.dumps(trial(int(args["strata_pair"]), args["strata_arm"])))
    else:
        host()
