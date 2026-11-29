"""Measure the first native status and subsequent ordinary reads on remounted APFS."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import tempfile
import threading
import shutil
import subprocess

from device_io import delta, flush
from footprint_mac import image_capacity
from device_apfs import remount
import trial as t


def one(a, base, arm):
    root = base / "apfs"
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
            base / "private.sparseimage",
        ],
        check=True,
    )
    with remount(base / "private.sparseimage", root) as sample:
        env = dict(
            HOME=str(base / "home"),
            PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            LANG="C",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
            STRATA_HOME=str(root / "state"),
            STRATA_TRACE=str(base / "trace"),
        )
        (base / "home").mkdir()
        repo = root / "repo"
        t.cmd([t.GIT, "init", "-q", "-b", "main", repo], env)
        for i in range(128):
            (repo / f"file-{i:03}").write_bytes(
                hashlib.shake_256(str(i).encode()).digest(131072)
            )
        t.cmd([t.GIT, "-C", repo, "add", "."], env)
        t.cmd(
            [
                t.GIT,
                "-C",
                repo,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-qm",
                "fixture",
            ],
            env,
        )
        rows = t.tree(repo, env)
        tree_id = t.cmd([t.GIT, "-C", repo, "rev-parse", "HEAD^{tree}"], env).strip()
        flush(root, False)
        initial_capacity = image_capacity(root)
        before = sample()
        warm = None
        allow = {}
        cert = None
        entries = None
        validation = None
        if arm != "git":
            t.cmd([a.anton, "register", repo], env)
            out, warm = t.measured(lambda: t.cmd([a.anton, "warm"], env))
            assert any(json.loads(line).get("warm") for line in out.splitlines())
        if arm == "proof":
            manifests = list((root / "state").rglob("index.sha256"))
            assert len(manifests) == 1
            if a.streams:
                from certify import certify

                (cert, entries), validation = t.measured(
                    lambda: certify(manifests[0].parent / "tree", rows)
                )
                assert entries["files"] == 128
            else:
                allow, validation = t.measured(
                    lambda: t.verify_seed(manifests[0].parent / "tree", rows)
                )
                assert len(allow) == 128
        flush(root, False)
        prep = delta(before, sample())
    phases = []
    with remount(base / "private.sparseimage", root) as sample:
        broker = (
            t.Broker(base, allow, tree_id) if arm == "proof" and not a.streams else None
        )
        env_proof = dict(
            env,
            ANTON_PROBE_RECEIPT=str(broker.receipt) if broker else "",
            ANTON_PROBE_CERT=str(cert) if cert else "",
            ANTON_PROBE_LIBRARY=str(a.lib),
            ANTON_PROBE_AUDIT=str(base / "audit"),
        )

        def phase(fn):
            start = sample()
            result, timing = t.measured(fn)
            flush(root, False)
            return result, dict(command=timing, device=delta(start, sample()))

        try:
            for i in range(4):
                dest = root / f"work{i}"
                opts = ["-C", repo, "worktree", "add", "--detach", dest, "HEAD"]
                adapter = a.anton if arm == "alpha4" or a.streams else a.capture_bin
                call = (
                    [t.GIT, *opts]
                    if arm == "git"
                    else [adapter, "dispatch", t.GIT, *opts]
                )
                e = env
                if broker:
                    e = dict(env, ANTON_CAPTURE_SOCKET=str(broker.path))
                    thread = threading.Thread(target=broker.capture, daemon=True)
                    thread.start()
                _, create = phase(lambda: t.cmd(call, e))
                if broker:
                    thread.join(4)
                    assert not thread.is_alive()
                binary = a.git if arm in ("matched", "proof") else t.GIT
                clean, status = phase(
                    lambda: t.cmd(
                        [binary, "-C", dest, "status", "--porcelain"],
                        env_proof if arm == "proof" else env,
                    )
                )
                assert clean == b""
                hits = 0
                if arm == "proof":
                    _, hits = map(int, (base / "audit").read_text().split())
                    assert hits == 128
                if broker:
                    broker.release()
                read = None
                read_case = "unopened"
                if i < 2:
                    selected = list(rows) if i == 1 else [b"file-000"]
                    read_case = "read_all" if i == 1 else "read_one"

                    def file_reads():
                        for name in selected:
                            data = (dest / os.fsdecode(name)).read_bytes()
                            assert len(data) == 131072

                    _, read = phase(file_reads)
                phases.append(
                    dict(
                        encounter=i + 1,
                        read_workload=read_case,
                        create=create,
                        first_status=status,
                        read=read,
                        hits=hits,
                    )
                )
            final_capacity = image_capacity(root)
            for i in range(4):
                t.verify_tree(root / f"work{i}", rows)
            old = (repo / "file-000").read_bytes()
            (root / "work0/file-000").write_bytes(b"one edit")
            assert (root / "work1/file-000").read_bytes() == old and (
                repo / "file-000"
            ).read_bytes() == old
            trace = base / "trace"
            assert (trace.read_text().splitlines() if trace.exists() else []) == (
                [] if arm == "git" else ["seed-hit"] * 4
            )
        finally:
            if broker:
                broker.close()
    return dict(
        arm=arm,
        certificate=entries,
        warm=warm,
        seed_validation=validation,
        prep_device=prep,
        phases=phases,
        initial_capacity=initial_capacity,
        final_capacity=final_capacity,
        verified=4,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("scratch", "git", "lib", "anton", "capture-bin", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--streams", action="store_true")
    a = p.parse_args()
    lo, hi = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(lo, 512), hi))
    binaries = {
        n: hashlib.sha256(getattr(a, n).read_bytes()).hexdigest()
        for n in ("git", "lib", "anton", "capture_bin")
    }
    if a.output.exists():
        data = json.loads(a.output.read_text())
        if data.get("binaries") != binaries or data.get("stream_proof") != a.streams:
            raise ValueError("choose a new output for different binaries or proof mode")
    else:
        data = dict(
            status="RUNNING", binaries=binaries, stream_proof=a.streams, trials=[]
        )
    schedule = [(block, arm) for block, arms in enumerate(t.ORDERS, 1) for arm in arms]
    assert [(r["block"], r["arm"]) for r in data["trials"]] == schedule[
        : len(data["trials"])
    ]
    for block, arms in enumerate(t.ORDERS, 1):
        for arm in arms:
            if len(data["trials"]) > schedule.index((block, arm)):
                continue
            tmp = Path(tempfile.mkdtemp(dir=a.scratch)).resolve()
            try:
                observation = one(a, tmp, arm)
            finally:
                if not os.path.ismount(tmp / "apfs"):
                    shutil.rmtree(tmp)
            data["trials"].append(dict(block=block, **observation))
            a.output.write_text(json.dumps(data, indent=2) + "\n")
            print(block, arm, flush=True)
    data["status"] = "COMPLETE"
    a.output.write_text(json.dumps(data, indent=2) + "\n")
