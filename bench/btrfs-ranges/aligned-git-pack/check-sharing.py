"""Exercise the Rust consumer on real Btrfs with existing Git-linked worktrees."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile

from capacity import maps, mapped_pieces


def run(*argv, cwd=None, stdin=None, check=True):
    return subprocess.run(argv, cwd=cwd, stdin=stdin, check=check, capture_output=True)


def verify(root, writer, worker):
    run("chattr", "+m", root)
    repo = root / "source"
    run("git", "init", "-q", "--object-format=sha1", repo)
    def git(*args, cwd=repo):
        return run("git", *args, cwd=cwd).stdout
    path = Path("dir with spaces") / "sample.bin"
    source = repo / path
    source.parent.mkdir()
    data = random.Random(1951).randbytes(64 * 1024 + 13)
    source.write_bytes(data)
    (repo / "alias").symlink_to(path)
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    oid = git("rev-parse", f"HEAD:{path}").decode().strip()
    manifest, spans, fresh = (root / name for name in ("inputs", "spans", "new.pack"))
    manifest.write_text(f"{oid}\t{source}\n")
    spans.write_bytes(run(writer, "--bind-map", fresh, manifest).stdout)
    with fresh.open("rb") as stream:
        pack_id = run("git", "index-pack", "--strict", "--stdin", cwd=repo, stdin=stream).stdout.decode().split()[-1]
    pack = repo / f".git/objects/pack/pack-{pack_id}.pack"
    fresh.unlink()
    # Fixture-only removal of a verified, now-packed loose duplicate.
    loose = repo / ".git/objects" / oid[:2] / oid[2:]
    loose.unlink()
    peers = [root / f"linked {n}" for n in range(35)]
    for peer in peers:
        git("worktree", "add", "-q", "--detach", peer)
    clean = [repo, *peers[:-3]]
    dirty, redirect, sparse = peers[-3:]
    with (dirty / path).open("r+b") as handle:
        handle.write(bytes([data[0] ^ 1]))
    outside = root / "outside"
    outside.write_bytes(data)
    (redirect / path).unlink()
    (redirect / path).symlink_to(outside)
    with (sparse / path).open("wb") as handle:
        handle.truncate(len(data))
    # A second tracked name through another hard link should retain its ordinary inode.
    alias = root / "existing-link"
    os.link(source, alias)
    fd = os.open(source, os.O_RDONLY)
    try:
        before = source.stat()
        original_pack = hashlib.sha256(pack.read_bytes()).digest()
        worker_result = json.loads(run(worker, pack, spans, repo).stdout)
        assert worker_result["worktrees"] == 36 and worker_result["files"] == 34, worker_result
        assert worker_result["skipped_paths"] == 2 and worker_result["failed_ranges"] == 0
        assert worker_result["different_ranges"] == 1 and worker_result["calls"] == 4
        assert worker_result["accepted"] == 33 * 65536 + 4096
        pack_map = maps(pack)
        header, *span_rows = spans.read_text().splitlines()
        assert header == "anton-pack-spans-v1\t" + pack_id
        for line in span_rows:
            _, pos, offset, length = line.split("\t")
            exemplar = mapped_pieces(pack_map, int(pos), int(length))
            for tree in clean:
                assert mapped_pieces(maps(tree / path), int(offset), int(length)) == exemplar
        for tree in clean:
            assert (tree / path).read_bytes() == data and not git("status", "--porcelain", cwd=tree)
        assert os.pread(fd, len(data), 0) == data
        assert source.stat().st_ino == before.st_ino == alias.stat().st_ino
        assert source.stat().st_mode == before.st_mode and source.stat().st_mtime_ns == before.st_mtime_ns
        assert (dirty / path).read_bytes() == bytes([data[0] ^ 1]) + data[1:]
        assert (redirect / path).is_symlink() and outside.read_bytes() == data
        assert (sparse / path).read_bytes() == bytes(len(data)) and (sparse / path).stat().st_blocks == 0
        for tree in (dirty, redirect, sparse):
            assert git("status", "--porcelain", cwd=tree).strip()
        assert json.loads(run(worker, pack, spans, repo).stdout) == worker_result
        git("fsck", "--full")
        assert hashlib.sha256(pack.read_bytes()).digest() == original_pack
        assert git("cat-file", "blob", oid) == data
        bad = root / "bad-spans"
        bad.write_text(header + f"\n{oid}\t1\t0\t4096\n")
        assert run(worker, pack, bad, repo, check=False).returncode
        other_map = root / "stale"
        other_map.write_text(spans.read_text().replace(pack_id, "0" * 40, 1))
        assert run(worker, pack, other_map, repo, check=False).returncode
        return dict(git=git("--version").decode().strip(), kernel=os.uname().release,
                    report=worker_result, logical_bytes_per_asset=len(data), proved_clean_trees=len(clean),
                    checks=["native index-pack --strict and fsck --full", "multi-destination physical extents",
                            "dirty mismatch", "symlink exclusion", "sparse exclusion", "open descriptor",
                            "hardlink inode", "mtime and mode", "byte-identical pack", "repeat",
                            "malformed map rejection", "stale pack identity rejection"])
    finally:
        os.close(fd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("writer", type=Path)
    parser.add_argument("worker", type=Path)
    parser.add_argument("scratch", type=Path)
    a = parser.parse_args()
    assert run("findmnt", "-T", a.scratch, "-no", "FSTYPE").stdout.strip() == b"btrfs"
    with tempfile.TemporaryDirectory(dir=a.scratch) as scratch:
        print(json.dumps(verify(Path(scratch).resolve(), a.writer.resolve(), a.worker.resolve()), indent=2))
