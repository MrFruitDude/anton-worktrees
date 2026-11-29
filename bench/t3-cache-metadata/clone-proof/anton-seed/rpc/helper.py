"""Test-only wrapper for one pinned disposable T3 fixture."""

import fcntl
import hashlib
import json
import os
import resource
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "monitor-app"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "direct"))
import bootstrap_index as bootstrap
import run as standalone

root = Path(os.environ["STRATA_HOME"]).parent
receipt_file = root / "receipt.json"
paths = root / "paths.nul"


original_git = bootstrap.git


def issue(repo, *args, **kwargs):
    return original_git(repo, "-c", "core.fsmonitor=true", *args, **kwargs)


def certify():
    (marker,) = Path(os.environ["STRATA_HOME"]).rglob("index.sha256")
    bundle = marker.parent
    seed = bundle / "tree"
    with (bundle.parent / "lock").open("rb") as lease:
        fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
        raw = (bundle / "index").read_bytes()
        rows = standalone.statless_rows(raw)
        hashed = hashlib.sha256(raw).hexdigest()
        assert marker.read_text() == hashed
        resource.setrlimit(
            resource.RLIMIT_NOFILE,
            (1024, resource.getrlimit(resource.RLIMIT_NOFILE)[1]),
        )
        digest = bootstrap.prove(seed, rows)
        assert digest["files"] == 6001
        tree = bootstrap.git(root / "fixture", "ls-tree", "-rz", "HEAD")
        expected = {}
        for item in tree.rstrip(b"\0").split(b"\0"):
            head, filename = item.split(b"\t", 1)
            mode, kind, oid = head.split()
            assert kind == b"blob"
            expected[os.fsdecode(filename)] = (
                int(mode, 8),
                bytes.fromhex(oid.decode()),
            )
        assert expected == {p: (m, oid) for p, m, oid in rows}
        info = seed.stat()
        paths.write_bytes(b"".join(os.fsencode(p) + b"\0" for p, _, _ in rows))
        receipt_file.write_text(
            json.dumps(
                {
                    "identity": [info.st_dev, info.st_ino],
                    "index_sha256": hashed,
                    "bundle": str(bundle),
                    "certificate": digest,
                }
            )
        )


def post(wt):
    before = time.monotonic_ns()
    receipt = json.loads(receipt_file.read_text())
    bundle = Path(receipt["bundle"])
    receipt["identity"] = tuple(receipt["identity"])
    bootstrap.git = issue
    token_observation = {}
    if cli := os.environ.get("ANTON_BENCH_TOKEN_CLIENT"):
        from issue import obtain

        def query(repo, admin):
            extension, timing = obtain(
                cli, repo, admin, bootstrap.native_token, bootstrap.git
            )
            token_observation.update(timing)
            return extension, timing

        standalone.native_token = query
    result = standalone.install(
        wt, bundle, receipt, Path(os.environ["PROOF_EXE"]), paths
    )
    if token_observation:
        result["token_query"] = token_observation
    result["helper_body_ms"] = (time.monotonic_ns() - before) / 1e6
    with (root / "handoff.jsonl").open("a") as log:
        print(json.dumps(result), file=log)
    assert result["installed"], result


if __name__ == "__main__":
    if sys.argv[1] == "certify":
        certify()
    elif receipt_file.exists():
        (wt,) = [
            Path(p)
            for p in sys.argv[2:]
            if Path(p).is_absolute()
            and Path(p).parent == root / "profile/worktrees/fixture"
        ]
        post(wt)
