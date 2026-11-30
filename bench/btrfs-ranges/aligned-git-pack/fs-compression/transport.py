"""Measure ordinary Git protocol-v2 transfers from packs containing the same source files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


def run(args, env, cwd, **kw):
    return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, **kw).stdout


def verify_stream(path):
    raw = path.read_bytes()
    assert raw[:8] == b"PACK" + (2).to_bytes(4, "big") and hashlib.sha1(raw[:-20]).digest() == raw[-20:]
    return dict(bytes=len(raw), objects=int.from_bytes(raw[8:12], "big"), sha256=hashlib.sha256(raw).hexdigest())


def experiment(a, base):
    env = dict(PATH=os.environ["PATH"], HOME=str(base), LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
               GIT_AUTHOR_EMAIL="fixture@example.invalid", GIT_COMMITTER_EMAIL="fixture@example.invalid",
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    g = lambda repo, *args, **kw: run(["git", *args], env, repo, **kw)
    g(base, "clone", "-q", "--bare", a.bundle.resolve(), "objects")
    originals = base / "objects"
    assert g(originals, "rev-parse", "main^{tree}").decode().strip() == "b9fd7825cf27b09c946322d8f54d52884813154b"
    inventory = json.loads(a.fixture.read_text())["runs"][0]["files"]
    largest = Path(max(inventory.values(), key=lambda x: x["size"])["source_path"])
    rows = []
    for arm in ("ordinary", "aligned", "delta-base"):
        upstream = base / arm
        g(base, "init", "-qb", "main", upstream)
        g(upstream, "config", "gc.auto", "0")
        for oid, record in inventory.items():
            path = upstream / record["source_path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            data = g(originals, "cat-file", "blob", oid)
            assert hashlib.sha256(data).hexdigest() == record["sha256"]
            path.write_bytes(data)
        g(upstream, "add", ".")
        g(upstream, "commit", "-qm", "fixture")
        head = g(upstream, "rev-parse", "HEAD").decode().strip()
        if arm == "ordinary":
            raw = g(upstream, "pack-objects", "--stdout", input=("\n".join(inventory) + "\n").encode())
        else:
            manifest = base / "source.tsv"
            manifest.write_text("".join(f"{oid}\t{upstream / record['source_path']}\n"
                                        for oid, record in inventory.items()))
            new = base / (arm + ".pack")
            flags = ["--delta-base"] if arm == "delta-base" else []
            run([a.writer.resolve(), *flags, new, manifest], env, base)
            raw = new.read_bytes()
        g(upstream, "index-pack", "--stdin", "--strict", input=raw)
        for oid in inventory:
            (upstream / ".git/objects" / oid[:2] / oid[2:]).unlink()
        g(upstream, "fsck", "--full")
        downstream = base / (arm + "-client")

        def transfer(name, args):
            trace = base / f"{arm}-{name}.pack"
            start = time.monotonic_ns()
            run(["git", "-c", "protocol.version=2", *args], {**env, "GIT_TRACE_PACKFILE": str(trace)}, base)
            ms = (time.monotonic_ns() - start) / 1e6
            return dict(**verify_stream(trace), wall_ms=ms)

        full = transfer("clone", ["clone", "-q", "--no-local", upstream.as_uri(), downstream])
        assert g(downstream, "rev-parse", "HEAD").decode().strip() == head
        assert not g(downstream, "status", "--porcelain")
        for record in inventory.values():
            assert hashlib.sha256((downstream / record["source_path"]).read_bytes()).hexdigest() == record["sha256"]
        with (upstream / largest).open("ab") as out:
            out.write(b"\n// Transport fixture edit.\n")
        g(upstream, "commit", "-qam", "one edit")
        fetch = transfer("fetch", ["-C", downstream, "fetch", "-q", "origin"])
        g(downstream, "merge", "--ff-only", "origin/main")
        assert (downstream / largest).read_bytes() == (upstream / largest).read_bytes()
        assert g(downstream, "rev-parse", "HEAD") == g(upstream, "rev-parse", "HEAD")
        g(downstream, "fsck", "--full")
        rows.append(dict(arm=arm, initial_commit=head, final_commit=g(upstream, "rev-parse", "HEAD").decode().strip(),
                         incoming_full_pack=full, incoming_incremental_pack=fetch, stored_asset_pack=len(raw)))
    for field in ("initial_commit", "final_commit"):
        assert len({row[field] for row in rows}) == 1
    return dict(status="COMPLETE", git=g(base, "--version").decode().strip(), paths=len(inventory),
                logical_bytes=sum(r["size"] for r in inventory.values()), results=rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("writer", type=Path)
    p.add_argument("bundle", type=Path)
    p.add_argument("fixture", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        print(json.dumps(experiment(args, Path(scratch)), indent=2))
