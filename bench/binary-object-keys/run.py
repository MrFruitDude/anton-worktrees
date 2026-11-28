#!/usr/bin/env python3
"""Counterbalanced v4 hex-OID versus experimental v5 packed-OID queue replay.

The fixture is a private shared-object clone of the public T3 source. Only the
requested sparse cone is checked out. See README.md for limits and invocation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import shutil
import sqlite3
import subprocess
import tempfile
import time


def call(args: list[str], env: dict[str, str], *, cwd: Path | None = None) -> bytes:
    p = subprocess.run(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        raise RuntimeError(f"{args!r} failed ({p.returncode}): {p.stderr.decode(errors='replace')}")
    return p.stdout


def git(repo: Path, args: list[str], env: dict[str, str]) -> bytes:
    return call(["git", "-C", str(repo), *args], env)


def child_usage() -> dict[str, float | int]:
    u = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"cpu_seconds": u.ru_utime + u.ru_stime,
            "input_blocks": u.ru_inblock, "output_blocks": u.ru_oublock}


def delta(a: dict, b: dict) -> dict:
    return {k: b[k] - a[k] for k in a}


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def git_env(home: Path) -> dict[str, str]:
    return {**os.environ, "HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}


def make_fixture(source: Path, revision: str, cones: list[str], worktree_count: int,
                 root: Path) -> tuple[Path, list[Path], dict]:
    home = root / "home"
    home.mkdir(mode=0o700)
    env = git_env(home)
    repo = root / "source"
    call(["git", "clone", "--shared", "--no-checkout", str(source), str(repo)], env)
    git(repo, ["config", "extensions.worktreeConfig", "true"], env)
    git(repo, ["sparse-checkout", "init", "--cone", "--sparse-index"], env)
    git(repo, ["sparse-checkout", "set", *cones], env)
    git(repo, ["checkout", "--detach", revision], env)
    roots = [repo]
    for index in range(worktree_count):
        linked = root / f"linked-{index:02d}"
        git(repo, ["worktree", "add", "--detach", "--no-checkout", str(linked), revision], env)
        git(linked, ["sparse-checkout", "init", "--cone", "--sparse-index"], env)
        git(linked, ["sparse-checkout", "set", *cones], env)
        git(linked, ["checkout", "--detach", revision], env)
        roots.append(linked)
    listing = git(repo, ["ls-files", "--stage", "--sparse", "-z"], env)
    if b"\0" not in listing or not listing:
        raise RuntimeError("fixture sparse index is empty")
    dirty = {}
    for path in roots:
        status = git(path, ["status", "--porcelain"], env)
        if status:
            dirty[str(path)] = status[:300]
    if dirty:
        raise RuntimeError(f"fixture checkout is not clean: {dirty}")
    return repo, roots, env


def database(state: Path) -> Path:
    matches = sorted(state.rglob("*-v[45].sqlite3"))
    if len(matches) != 1:
        raise RuntimeError(f"expected exactly one worker database, found {matches}")
    return matches[0]


def canonical_rows(path: Path, version: int) -> dict:
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        user_version = db.execute("PRAGMA user_version").fetchone()[0]
        if user_version != version:
            raise RuntimeError(f"database version {user_version}, expected {version}")
        rows = db.execute("SELECT root,path,mode,blob FROM files ORDER BY root,path,mode,blob").fetchall()
        names = dict(db.execute("SELECT id,name FROM path_names")) if version >= 4 else {}
        canonical = []
        for root, path_key, mode, object_key in rows:
            name = names[path_key] if isinstance(path_key, int) else path_key
            oid = object_key.hex().encode() if version == 5 else object_key
            canonical.append((bytes(name), bytes(mode), bytes(oid)))
        page_count = db.execute("PRAGMA page_count").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
    return {"user_version": user_version, "rows": len(canonical),
            "canonical_sha256": hashlib.sha256(repr(sorted(canonical)).encode()).hexdigest(),
            "page_count": page_count, "page_size": page_size}


def one_run(label: str, binary: Path, source: Path, revision: str, cone: str,
            scratch: Path, pair: int, enabled: bool, worktrees: int) -> dict:
    root = Path(tempfile.mkdtemp(prefix=f"oid-{pair}-{label}-", dir=scratch))
    try:
        cones = [part for part in cone.split(",") if part]
        repo, roots, env = make_fixture(source, revision, cones, worktrees, root)
        state = root / "state"
        env["STRATA_HOME"] = str(state)
        if enabled:
            env["ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS"] = "1"
        call([str(binary), "register", str(repo)], env)
        before = child_usage()
        load_before = list(os.getloadavg())
        start = time.perf_counter()
        reports, report = [], None
        for _ in range(40):
            stdout = call([str(binary), "maintain"], env)
            reports.extend(json.loads(line) for line in stdout.splitlines() if line.startswith(b"{"))
            if len(reports) > 0:
                report = reports[-1]
            if report and report.get("status") == "idle":
                break
        elapsed = time.perf_counter() - start
        load_after = list(os.getloadavg())
        process = delta(before, child_usage())
        if not reports or not report or report.get("status") != "idle":
            raise RuntimeError(f"worker did not reach idle: {reports[-5:]}")
        dbpath = database(state)
        version = 5 if enabled else 4
        identity = canonical_rows(dbpath, version)
        if any(git(path, ["status", "--porcelain"], env) for path in roots):
            raise RuntimeError("worker changed Git checkout status")
        db_stat = dbpath.stat()
        return {"pair": pair, "arm": label, "fixture": {"tracked_rows": identity["rows"],
                "worktrees": len(roots), "commit": revision, "cone": cone}, "worker_reports": reports,
                "worker": {"ticks": len(reports),
                           "reindexed_worktrees": sum(r.get("reindexed_worktrees", 0) for r in reports),
                           "files_checked": sum(r.get("files_checked", 0) for r in reports),
                           "bytes_accepted": sum(r.get("bytes_accepted", 0) for r in reports),
                           "final_status": report["status"]},
                "timing": {"wall_seconds": elapsed, "load_average_before": load_before,
                           "load_average_after": load_after, **process},
                "database": {**identity, "logical_bytes": db_stat.st_size,
                             "allocated_bytes": db_stat.st_blocks * 512,
                             "sha256": digest_file(dbpath), "path": dbpath.name}}
    finally:
        shutil.rmtree(root)


def compatibility_trial(candidate: Path, old: Path, source: Path, revision: str,
                        cone: str, scratch: Path) -> dict:
    """Show a V5-only upgrade, an older V4 writer, then V5 revalidation."""
    root = Path(tempfile.mkdtemp(prefix="oid-downgrade-", dir=scratch))
    try:
        cones = [part for part in cone.split(",") if part]
        repo, roots, env = make_fixture(source, revision, cones, 1, root)
        state = root / "state"
        env["STRATA_HOME"] = str(state)
        env["ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS"] = "1"
        call([str(candidate), "register", str(repo)], env)

        def maintain(binary: Path, experiment: bool) -> list[dict]:
            if experiment:
                env["ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS"] = "1"
            else:
                env.pop("ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS", None)
            reports = []
            for _ in range(40):
                data = call([str(binary), "maintain"], env)
                reports.extend(json.loads(line) for line in data.splitlines() if line.startswith(b"{"))
                if reports and reports[-1].get("status") == "idle":
                    return reports
            raise RuntimeError(f"maintenance failed to settle: {reports[-5:]}")

        initial = maintain(candidate, True)
        v5 = database(state)
        v5_before_old = digest_file(v5)
        old_reports = maintain(old, False)
        legacy = next(state.rglob("*-v4.sqlite3"), None)
        if legacy is None:
            raise RuntimeError("old binary did not create its legacy V4 fallback")
        v5_after_old = digest_file(v5)
        legacy_version = canonical_rows(legacy, 4)["user_version"]
        legacy_before_recheck = digest_file(legacy)

        env.pop("ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS", None)
        extra = repo / cones[-1] / "anton-object-key-downgrade-control.txt"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text("tracked update while legacy worker was active\n")
        git(repo, ["add", "--", str(extra.relative_to(repo))], env)
        git(repo, ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                   "commit", "-qm", "downgrade compatibility probe"], env)
        resumed = maintain(candidate, False)
        v5_after_recheck = digest_file(v5)
        legacy_after_recheck = digest_file(legacy)
        if not any(r.get("reindexed_worktrees", 0) >= 1 for r in resumed):
            raise RuntimeError("candidate did not revalidate V5 after old binary changed a checkout")
        if v5_before_old != v5_after_old:
            raise RuntimeError("old binary modified the V5 database")
        if legacy_before_recheck != legacy_after_recheck:
            raise RuntimeError("candidate modified the old binary's V4 database")
        if any(git(path, ["status", "--porcelain"], env) for path in roots):
            raise RuntimeError("compatibility check left a dirty checkout")
        return {"initial_v5_reports": initial, "old_binary_reports": old_reports,
                "candidate_resumed_reports": resumed,
                "v5_bytes": v5.stat().st_size, "legacy_v4_bytes": legacy.stat().st_size,
                "old_binary_preserved_v5": v5_before_old == v5_after_old,
                "candidate_preserved_legacy_v4": legacy_before_recheck == legacy_after_recheck,
                "v5_reindexed_after_downgrade_change": True,
                "legacy_user_version": legacy_version,
                "v5_user_version": canonical_rows(v5, 5)["user_version"]}
    finally:
        shutil.rmtree(root)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--cone", default="apps/server")
    parser.add_argument("--worktrees", type=int, default=12)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source, scratch = args.repository.resolve(strict=True), args.scratch.resolve(strict=True)
    fs = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", str(scratch)], text=True).strip()
    if fs != "btrfs":
        raise SystemExit(f"scratch must be Btrfs, found {fs}")
    runs = []
    for pair in range(args.pairs):
        order = [("v4", args.control.resolve(strict=True), False),
                 ("v5", args.candidate.resolve(strict=True), True)]
        if pair % 2:
            order.reverse()
        for label, binary, enabled in order:
            runs.append(one_run(label, binary, source, args.revision, args.cone,
                                 scratch, pair, enabled, args.worktrees))
    for pair in range(args.pairs):
        arms = [run for run in runs if run["pair"] == pair]
        if len(arms) != 2 or arms[0]["database"]["canonical_sha256"] != arms[1]["database"]["canonical_sha256"]:
            raise RuntimeError(f"v4/v5 canonical queue content differs in pair {pair}")
    compatibility = compatibility_trial(args.candidate.resolve(strict=True),
                                        args.control.resolve(strict=True), source,
                                        args.revision, args.cone, scratch)
    mount_options = subprocess.check_output(["findmnt", "-n", "-o", "OPTIONS", "-T", str(scratch)], text=True).strip()
    output = {"host": {"system": platform.system(), "release": platform.release(),
                       "machine": platform.machine()},
              "filesystem": fs, "mount_options": mount_options,
              "source": "$FIXTURE", "source_head": args.revision, "cone": args.cone,
              "control_sha256": digest_file(args.control.resolve(strict=True)),
              "candidate_sha256": digest_file(args.candidate.resolve(strict=True)),
              "pairs": args.pairs, "worktrees_per_fixture": args.worktrees,
              "runs": runs, "compatibility": compatibility}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps({"output": str(args.output), "runs": len(runs),
                      "arms": {arm: [r for r in runs if r["arm"] == arm]
                               for arm in ("v4", "v5")}}, indent=2))


if __name__ == "__main__":
    main()
