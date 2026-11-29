"""Measure four simultaneous 32 MiB checkouts on a dedicated APFS or Btrfs disk."""

import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import shlex
import time
import traceback

from device_io import delta, flush, linux_stats
from reader_trials import parallel, cmd

ORDER = (
    ("stock", "exclusive", "shared"),
    ("exclusive", "shared", "stock"),
    ("shared", "stock", "exclusive"),
)


def observe(a, root, mount_volume, arm):
    advice_arm = arm in ("native", "plain", "advice")
    label = arm
    arm = {"native": "stock", "plain": "exclusive", "advice": "shared"}.get(arm, arm)
    linux = sys.platform.startswith("linux")
    with mount_volume() as sample:
        home = root / "home"
        home.mkdir()
        env = dict(
            HOME=str(home),
            PATH=str(a.git.parent) + ":/usr/bin:/bin:/usr/sbin:/sbin",
            LANG="C",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
            STRATA_HOME=str(root / "state"),
            STRATA_TRACE=str(root / "trace"),
        )
        repo = root / "repo"
        cmd([a.git, "init", "-q", "-b", "main", repo], env)
        digests = {}
        for i in range(32):
            n = f"asset-{i:02}"
            data = hashlib.shake_256(n.encode()).digest(1048576)
            (repo / n).write_bytes(data)
            digests[n] = hashlib.sha256(data).digest()
        cmd([a.git, "-C", repo, "add", "."], env)
        cmd(
            [
                a.git,
                "-C",
                repo,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-qm",
                "assets",
            ],
            env,
        )
        control = root / "device-control"
        control.write_bytes(hashlib.shake_256(b"cold-control").digest(1048576))
        trees = root / "trees"
        trees.mkdir()
        flush(root, linux)
        before = sample()
        binary = a.new if arm == "shared" else a.old
        is_proof = arm == "shared-proof"
        if is_proof:
            binary = a.new
        cert = None
        if arm != "stock":
            cmd([binary, "register", repo], env)
            assert any(
                json.loads(line).get("warm")
                for line in cmd([binary, "warm"], env).stdout.splitlines()
            )
            if is_proof:
                import trial
                from certify import certify

                paths = list((root / "state").rglob("index.sha256"))
                assert len(paths) == 1
                cert, details = certify(paths[0].parent / "tree", trial.tree(repo, env))
                assert details["files"] == 32
        flush(root, linux)
        prep = delta(before, sample())
    with mount_volume() as sample:
        paths = [trees / f"tree{i}" for i in range(4)]
        prefix = [a.git] if arm == "stock" else [binary, "dispatch", a.git]
        before = sample()
        created, create_ms = parallel(
            [
                [*prefix, "-C", repo, "worktree", "add", "--detach", p, "HEAD"]
                for p in paths
            ],
            env,
        )
        assert all(x.returncode == 0 for x in created), [x.stderr for x in created]
        flush(root, linux)
        middle = sample()
        read_probe = None
        before_status = middle
        if advice_arm:
            from advice_trials import probe
            read_probe = probe(paths, digests, sample)
            before_status = sample()
        selected = a.git
        if is_proof:
            audits = Path(a.scratch) / ("audit-" + root.parent.name)
            audits.mkdir()
            wrapper = audits / "git-refresh"
            args = " ".join(shlex.quote(str(x)) for x in [a.probe_git])
            wrapper.write_text(
                f'#!/bin/sh\nexport ANTON_PROBE_AUDIT={shlex.quote(str(audits))}/status.$$\nexec {args} "$@"\n'
            )
            wrapper.chmod(0o700)
            selected = wrapper
        elif arm == "matched":
            selected = a.probe_git
        status_env = (
            dict(env, ANTON_PROBE_CERT=str(cert), ANTON_PROBE_LIBRARY=str(a.library))
            if is_proof
            else env
        )
        statuses, status_ms = parallel(
            [[selected, "-C", p, "status", "--porcelain"] for p in paths], status_env
        )
        assert all(x.returncode == 0 and not x.stdout for x in statuses)
        flush(root, linux)
        end = sample()
        proof_hits = []
        if is_proof:
            proof_hits = [
                int(file.read_text().split()[1]) for file in audits.glob("status.*")
            ]
            assert proof_hits == [32] * 4, proof_hits
            shutil.rmtree(audits)
        user_reads = []
        if getattr(a, "combined", False):
            for index, names in enumerate(([next(iter(digests))], list(digests))):
                initial = sample()
                start = time.monotonic_ns()
                for name in names:
                    assert len((paths[index] / name).read_bytes()) == 1048576
                wall = (time.monotonic_ns() - start) / 1e6
                user_reads.append(dict(ms=wall, device=delta(initial, sample())))
        trace = root / "trace"
        h = trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0
        for p in paths:
            assert all(
                hashlib.sha256((p / n).read_bytes()).digest() == v
                for n, v in digests.items()
            )
        (paths[0] / "asset-00").write_bytes(b"isolated edit")
        assert all(
            hashlib.sha256((p / "asset-00").read_bytes()).digest()
            == digests["asset-00"]
            for p in [repo, *paths[1:]]
        )
        assert (
            cmd([a.git, "-C", paths[0], "status", "--porcelain"], env).stdout
            == b" M asset-00\n"
        )
        start = sample()
        if linux:
            fd = os.open(control, os.O_RDONLY | os.O_DIRECT)
            try:
                with mmap.mmap(-1, 1048576) as out:
                    assert os.preadv(fd, [out], 0) == 1048576
            finally:
                os.close(fd)
        else:
            with control.open("rb", buffering=0) as c:
                fcntl.fcntl(c, 48, 1)
                assert len(c.read()) == 1048576
        positive = delta(start, sample())
        assert positive["read_bytes"] >= 1048576
        if advice_arm:
            assert h == (0 if arm == "stock" else 4), (label, h)
        if arm != "stock":
            cmd([binary, "clear-seeds"], env)
        return dict(
            arm=label,
            **({"read_probe": read_probe} if advice_arm else {}),
            prep=prep,
            create=delta(before, middle),
            first_status=delta(before_status, end),
            hits=h,
            proof_hits=proof_hits,
            user_reads=user_reads,
            create_process=create_ms,
            status_process=status_ms,
            positive_control=positive,
            verified=4,
        )


def guest():
    from types import SimpleNamespace

    assert os.getpid() == 1
    libc = ctypes.CDLL(None, use_errno=True)

    def mount(name, path, fs, options=None):
        if libc.mount(
            name,
            os.fsencode(path),
            fs,
            ctypes.c_ulong(1024 if fs == b"btrfs" else 0),
            options,
        ):
            raise OSError(ctypes.get_errno(), "mount")

    mount(b"proc", "/proc", b"proc")
    mount(b"sysfs", "/sys", b"sysfs")
    if not Path("/dev/vdb").exists():
        mount(b"devtmpfs", "/dev", b"devtmpfs")
    args = dict(
        v.split("=", 1) for v in Path("/proc/cmdline").read_text().split() if "=" in v
    )
    assert args["root"] == "/dev/vda" and args["init"] == "/init"
    root = Path("/fixture")

    @contextmanager
    def fixture_volume():
        mount(b"/dev/vdb", root, b"btrfs", b"compress=zstd:3")
        try:
            yield lambda: linux_stats(Path("/sys/block/vdb/stat").read_text())
        finally:
            flush(root, True)
            if libc.umount(os.fsencode(root)):
                raise OSError(ctypes.get_errno(), "umount")

    try:
        result = observe(
            SimpleNamespace(
                git=Path("/usr/bin/git"),
                old=Path("/usr/bin/exclusive"),
                new=Path("/usr/bin/shared"),
            ),
            root,
            fixture_volume,
            args["arm"],
        )
        payload = json.dumps(result).encode()
        assert len(payload) < 65536 - 36
        with open("/dev/vdc", "r+b", buffering=0) as record:
            record.write(
                len(payload).to_bytes(4, "little")
                + hashlib.sha256(payload).digest()
                + payload
            )
            os.fsync(record.fileno())
    except BaseException:
        traceback.print_exc()
    libc.reboot(0x4321FEDC)


if __name__ == "__main__":
    if "--guest" in sys.argv:
        guest()
    else:
        from device_apfs import remount

        p = argparse.ArgumentParser()
        for k in ("git", "old", "new", "scratch", "out"):
            p.add_argument("--" + k, type=Path, required=True)
        p.add_argument("--combined", action="store_true")
        p.add_argument("--advice", action="store_true")
        p.add_argument("--probe-git", type=Path)
        p.add_argument("--library", type=Path)
        a = p.parse_args()
        data = dict(
            status="RUNNING",
            binaries={
                k: hashlib.sha256(getattr(a, k).read_bytes()).hexdigest()
                for k in ("git", "old", "new")
            },
            runs=[],
        )
        if a.combined:
            arms = ("stock", "exclusive", "shared", "shared-proof")
            schedule = (
                arms,
                ("exclusive", "shared-proof", "stock", "shared"),
                ("shared-proof", "shared", "exclusive", "stock"),
                ("shared", "stock", "shared-proof", "exclusive"),
            )
            data["binaries"].update(
                probe_git=hashlib.sha256(a.probe_git.read_bytes()).hexdigest(),
                library=hashlib.sha256(a.library.read_bytes()).hexdigest(),
            )
        else:
            schedule = ORDER
            if a.advice:
                from advice_trials import ORDER as advice_schedule
                schedule = advice_schedule
        for block, arms in enumerate(schedule, 1):
            for arm in arms:
                tmp = Path(tempfile.mkdtemp(dir=a.scratch)).resolve()
                root = tmp / "apfs"
                image = tmp / "private.sparseimage"
                try:
                    subprocess.run(
                        [
                            "hdiutil",
                            "create",
                            "-quiet",
                            "-size",
                            "2g",
                            "-fs",
                            "APFS",
                            "-type",
                            "SPARSE",
                            image,
                        ],
                        check=True,
                    )
                    row = observe(a, root, lambda: remount(image, root), arm)
                finally:
                    if not os.path.ismount(root):
                        shutil.rmtree(tmp)
                data["runs"].append(dict(block=block, **row))
                print(block, arm, row["hits"], flush=True)
                a.out.write_text(json.dumps(data, indent=2) + "\n")
        data["status"] = "COMPLETE"
        a.out.write_text(json.dumps(data, indent=2) + "\n")
