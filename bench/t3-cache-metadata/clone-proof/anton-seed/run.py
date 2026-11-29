"""Disposable APFS protocol probe for the released Anton binary (regular SHA-1 blobs)."""

import argparse
import fcntl
import hashlib
import json
import os
import platform
import resource
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "monitor-app"))
from bootstrap_index import native_token, prove, read_v2

GIT = "/opt/homebrew/bin/git"


def invoke(*args, check=True, **kwargs):
    return subprocess.run(args, check=check, capture_output=True, timeout=120, **kwargs)


def git(wt, *args, **kwargs):
    return invoke(GIT, "-C", wt, *args, **kwargs)


def require(value, message):
    if not value:
        raise RuntimeError(message)


def index_path(wt):
    return Path(
        os.fsdecode(
            git(
                wt, "rev-parse", "--path-format=absolute", "--git-path", "index"
            ).stdout.rstrip(b"\n")
        )
    )


def proof_scan(proof, seed, wt, paths):
    result = invoke(proof, seed, wt, paths, check=False)
    lines = result.stdout.decode().splitlines()
    fields = dict(item.split("=") for item in lines[0].split())
    return {
        "code": result.returncode,
        "files": int(fields["eligible"]),
        "fallback": int(fields["fallback"]),
        "ms": float(fields["scan_ms"]),
        "reasons": lines[1:],
    }


def statless_rows(data):
    rows, extensions = read_v2(data)
    require(rows and not (extensions.keys() - {b"TREE"}), "unrecognized seed index")
    offset = 12
    for name, _, _ in rows:
        fields = struct.unpack_from(">10I", data, offset)
        require(not any(fields[:6] + fields[7:]), "nonzero cached stats")
        offset += (62 + len(os.fsencode(name)) + 8) & ~7
    return rows


def changed(wt, sample):
    path = wt / sample
    before = path.stat()
    with path.open("r+b") as file:
        byte = file.read(1)
        file.seek(0)
        file.write(bytes([byte[0] ^ 1]))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    require(
        path.stat().st_size == before.st_size
        and path.stat().st_mtime_ns == before.st_mtime_ns,
        "mtime control failed",
    )


def install(wt, bundle, receipt, proof, paths, during=None, after_proof=None):
    seed = bundle / "tree"
    index = index_path(wt)
    lock = index.with_name("index.lock")
    with (bundle.parent / "lock").open("rb") as lease:
        fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
        seed_stat = seed.stat()
        require(
            (seed_stat.st_dev, seed_stat.st_ino) == receipt["identity"]
            and seed_stat.st_flags & stat.UF_IMMUTABLE,
            "seed identity changed",
        )
        original = index.read_bytes()
        require(
            original == (bundle / "index").read_bytes()
            and hashlib.sha256(original).hexdigest() == receipt["index_sha256"]
            and (bundle / "index.sha256").read_text() == receipt["index_sha256"],
            "checkout index does not match verified seed",
        )
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        published = False
        try:
            with os.fdopen(fd, "wb") as stream:
                require(index.read_bytes() == original, "active index changed")
                extension, timing = native_token(wt, index.parent)
                if during:
                    during()
                scan = proof_scan(proof, seed, wt, paths)
                result = {
                    "proof": scan,
                    "daemon_ms": timing["daemon_ms"],
                    "token_ms": timing["token_ms"],
                    "installed": False,
                }
                if scan["code"]:
                    return result
                require(index.read_bytes() == original, "active index changed")
                if after_proof:
                    after_proof()
                payload = original[:-20] + extension
                stream.write(payload + hashlib.sha1(payload).digest())
                stream.flush()
                os.fchmod(stream.fileno(), stat.S_IMODE(index.stat().st_mode))
                os.fsync(stream.fileno())
            os.replace(lock, index)
            published = True
            result["installed"] = True
            return result
        finally:
            if not published:
                lock.unlink()


def trace_refresh(wt, directory, number):
    trace = directory / f"trace-{number}.jsonl"
    start = time.perf_counter_ns()
    git(
        wt,
        "update-index",
        "-q",
        "--refresh",
        "--force-write-index",
        env={**os.environ, "GIT_TRACE2_EVENT": str(trace)},
    )
    ms = (time.perf_counter_ns() - start) / 1e6
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    sums = {
        e["key"]: int(e["value"])
        for e in events
        if e.get("key") in ("refresh/sum_scan", "refresh/sum_lstat")
    }
    require("refresh/sum_scan" in sums, "missing Git refresh trace")
    return dict(ms=round(ms, 3), **sums)


def run(a, root):
    state, repo, shim = root / "state", root / "repo", root / "shim"
    home = root / "home"
    home.mkdir(mode=0o700)
    os.environ.update(
        HOME=str(home),
        STRATA_HOME=str(state),
        STRATA_TRACE=str(root / "hits"),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
    )
    git(root, "clone", "-q", "-b", a.branch, a.fixture, str(repo))
    invoke(a.anton, "register", repo)
    shim.mkdir()
    (shim / "git").symlink_to(a.anton)
    os.environ["PATH"] = str(shim) + ":" + os.environ["PATH"]
    trees = []

    def create(name, hit=True):
        wt = root / name
        trace = root / "hits"
        before = trace.read_bytes() if trace.exists() else b""
        invoke(shim / "git", "-C", repo, "worktree", "add", "--detach", wt, "HEAD")
        trees.append(wt)
        if hit:
            require(
                trace.read_bytes()[len(before) :].splitlines() == [b"seed-hit"],
                "cache miss",
            )
        return wt

    def monitor(enabled):
        if enabled:
            git(repo, "config", "--local", "core.fsmonitor", "true")
        else:
            result = git(
                repo, "config", "--local", "--unset-all", "core.fsmonitor", check=False
            )
            require(
                result.returncode in (0, 5), "could not disable fixture file monitor"
            )

    try:
        create("first", hit=False)
        invoke(a.anton, "warm")
        (marker,) = state.rglob("index.sha256")
        bundle = marker.parent
        seed = bundle / "tree"
        with (bundle.parent / "lock").open("rb") as lease:
            fcntl.flock(lease, fcntl.LOCK_SH)
            raw = (bundle / "index").read_bytes()
            hashed = hashlib.sha256(raw).hexdigest()
            require(hashed == marker.read_text(), "seed receipt mismatch")
            rows = statless_rows(raw)
            target = {}
            for record in git(repo, "ls-tree", "-rz", "HEAD").stdout.split(b"\0"):
                if not record:
                    continue
                header, path = record.split(b"\t", 1)
                mode, kind, oid = header.split()
                require(kind == b"blob", "unsupported tree entry")
                target[os.fsdecode(path)] = (int(mode, 8), bytes.fromhex(oid.decode()))
            require(target == {n: (m, oid) for n, m, oid in rows}, "target rows differ")
            # The independent blob checker pins a directory descriptor per parent.
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            parents = {parent for name, _, _ in rows for parent in Path(name).parents}
            needed = len(parents) + 32
            if soft < needed:
                resource.setrlimit(resource.RLIMIT_NOFILE, (needed, hard))
            certificate = prove(seed, rows)
            receipt = {
                "identity": (seed.stat().st_dev, seed.stat().st_ino),
                "index_sha256": hashed,
            }
            busy = invoke(a.anton, "clear-seeds", check=False)
            require(
                busy.returncode and b"cache busy" in busy.stderr and marker.exists(),
                "clear did not respect the held lease",
            )
        paths = root / "paths.nul"
        paths.write_bytes(b"".join(os.fsencode(n) + b"\0" for n, _, _ in rows))
        sample = next(
            n
            for n, mode, _ in rows
            if mode == 0o100644 and n.endswith(".ts") and (seed / n).stat().st_size > 32
        )
        result = {
            "git": git(repo, "--version").stdout.decode().strip(),
            "macos": platform.mac_ver()[0],
            "machine": platform.machine(),
            "binary_sha256": hashlib.sha256(a.anton.read_bytes()).hexdigest(),
            "commit": git(repo, "rev-parse", "HEAD").stdout.decode().strip(),
            "tree": git(repo, "rev-parse", "HEAD^{tree}").stdout.decode().strip(),
            "index_sha256": hashed,
            "certificate": certificate,
            "clear_busy": True,
            "sample": sample,
            "refresh": [],
            "controls": [],
        }
        for i, arm in enumerate(
            [
                "release",
                "monitor",
                "token",
                "monitor",
                "token",
                "release",
                "token",
                "release",
                "monitor",
            ]
        ):
            monitor(False)
            wt = create(f"refresh-{i}")
            row = {"arm": arm}
            if arm != "release":
                monitor(True)
            if arm == "token":
                begin = time.perf_counter_ns()
                row.update(install(wt, bundle, receipt, a.proof, paths))
                row["handoff_ms"] = round((time.perf_counter_ns() - begin) / 1e6, 3)
                require(row["installed"], "clean clone proof failed")
            row.update(trace_refresh(wt, root, i))
            require(not git(wt, "status", "--porcelain").stdout, "expected clean")
            result["refresh"].append(row)
        for case, config in [
            ("after", []),
            ("after", ["-c", "core.trustctime=false"]),
            ("after", ["-c", "core.checkStat=minimal"]),
            ("before-proof", []),
            ("after-proof-before-index", []),
            ("monitor-disabled", []),
            ("daemon-restarted", []),
        ]:
            monitor(False)
            wt = create("control-" + str(len(result["controls"])))
            monitor(True)
            index = index_path(wt)
            original = index.read_bytes()
            hook = (
                (lambda wt=wt: changed(wt, sample)) if case == "before-proof" else None
            )
            late = (
                (lambda wt=wt: changed(wt, sample))
                if case == "after-proof-before-index"
                else None
            )
            row = install(wt, bundle, receipt, a.proof, paths, hook, late)
            if hook:
                require(
                    not row["installed"]
                    and row["proof"]["fallback"] == 1
                    and index.read_bytes() == original,
                    "published an unproved index",
                )
            else:
                require(row["installed"], "clean control declined")
                if case == "monitor-disabled":
                    monitor(False)
                if case == "daemon-restarted":
                    git(wt, "fsmonitor--daemon", "stop")
                if not late:
                    changed(wt, sample)
            seen = git(
                wt,
                *config,
                "--no-optional-locks",
                "status",
                "--porcelain",
                "--untracked-files=no",
            ).stdout
            require(
                seen == b" M " + os.fsencode(sample) + b"\n", f"missed edit in {case}"
            )
            result["controls"].append(
                dict(case=case, config=config, detected=True, **row)
            )
        final = prove(seed, rows)
        require(final["bytes"] == certificate["bytes"], "sealed seed changed")
        result["final_seed"] = final
        return result
    finally:
        for wt in trees:
            git(wt, "fsmonitor--daemon", "stop", check=False)
        invoke(a.anton, "clear-seeds")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("anton", "fixture", "proof", "output"):
        parser.add_argument(
            "--" + name, type=lambda p: Path(p).resolve(), required=True
        )
    parser.add_argument("--branch", default="main")
    args = parser.parse_args()
    require(
        platform.system() == "Darwin" and shutil.which(GIT),
        "requires macOS and Homebrew Git",
    )
    with tempfile.TemporaryDirectory(
        prefix="anton-seed-proof-", dir="/private/tmp"
    ) as scratch:
        results = run(args, Path(scratch))
    args.output.write_text(json.dumps(results, indent=2) + "\n")
