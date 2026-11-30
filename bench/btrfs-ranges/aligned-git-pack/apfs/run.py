"""Make standard Git packs by patching whole-file APFS clones of public text."""
import argparse
from collections import Counter
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import runpy
import stat
import struct
import subprocess
import tempfile
import time
import zlib

PAGE = 4096
STRIPE = 16 * PAGE
EMPTY_STORED = b"\0\0\0\xff\xff"
EMPTY_FIXED_STORED = b"\x02\0\0\0\xff\xff"
PACK_HEADER = b"PACK" + struct.pack(">II", 2, 1)
TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
BUNDLE_SHA = "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"


class Ineligible(ValueError):
    pass


def git_id(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def object_header(length):
    result = bytearray([(3 << 4) | (length & 15)])
    length >>= 4
    while length:
        result[-1] |= 0x80
        result.append(length & 127)
        length >>= 7
    return bytes(result)


def padding(length):
    sixes = length % 5
    if length < 6 * sixes:
        raise Ineligible("compressed prefix does not leave a representable empty-block gap")
    return EMPTY_FIXED_STORED * sixes + EMPTY_STORED * ((length - 6 * sixes) // 5)


def deflate(data, finish):
    stream = zlib.compressobj(level=9, wbits=-15)
    return stream.compress(data) + stream.flush(zlib.Z_FINISH if finish else zlib.Z_FULL_FLUSH)


def plan(data):
    if not data:
        raise Ineligible("empty asset")
    digest = hashlib.sha1()
    edits, unchanged = [], []
    header = PACK_HEADER + object_header(len(data)) + b"\x78\xda"
    for position in range(0, len(data), STRIPE):
        stripe = data[position:position + STRIPE]
        last = position + len(stripe) == len(data)
        if len(stripe) <= PAGE:
            final = header + deflate(stripe, True)
            edits.append((position, final))
            digest.update(final)
            ending = position + len(final)
        else:
            prefix = header + deflate(stripe[:PAGE], False)
            remainder = stripe[PAGE:]
            gap = PAGE - len(prefix) - 5
            if gap < 0:
                raise Ineligible(f"stripe at {position} has an incompressible prefix")
            patch = prefix + padding(gap) + struct.pack("<BHH", int(last), len(remainder), 0xffff ^ len(remainder))
            assert len(patch) == PAGE
            edits.append((position, patch))
            unchanged.append((position + PAGE, len(remainder)))
            digest.update(patch)
            digest.update(remainder)
            ending = position + len(stripe)
        header = b""
    checksum = struct.pack(">I", zlib.adler32(data))
    digest.update(checksum)
    edits.append((ending, checksum + digest.digest()))
    return edits, unchanged, ending + 24


def clone(src, dst):
    expected = src.lstat()
    assert stat.S_ISREG(expected.st_mode) and expected.st_uid == os.geteuid()
    if LIB.clonefile(os.fsencode(src), os.fsencode(dst), 3):
        raise OSError(ctypes.get_errno(), "clonefile")


def mutate_clone(source, dest, expected_oid):
    clone(source, dest)
    try:
        with dest.open("r+b", buffering=0) as file:
            original = file.read()
            assert git_id(original) == expected_oid
            edits, unchanged, final_size = plan(original)
            changed = []
            for offset, data in edits:
                if original[offset:offset + len(data)] != data:
                    assert os.pwrite(file.fileno(), data, offset) == len(data)
                    changed.append((offset, len(data)))
            os.ftruncate(file.fileno(), final_size)
            os.fsync(file.fileno())
            file.seek(0)
            packed = file.read()
        start = len(PACK_HEADER) + len(object_header(len(original)))
        assert len(packed) == final_size and packed[:len(PACK_HEADER)] == PACK_HEADER
        assert hashlib.sha1(packed[:-20]).digest() == packed[-20:]
        assert zlib.decompress(packed[start:-20]) == original
        assert all(packed[off:off + length] == original[off:off + length] for off, length in unchanged)
        return dict(logical_pack_bytes=final_size, write_calls=len(changed),
                    written_bytes=sum(n for _, n in changed), unchanged_ranges=unchanged)
    except Exception:
        dest.unlink()
        raise


def map_pages(path):
    rows = []
    with path.open("rb") as file:
        size = path.stat().st_size
        for position in range(0, size, PAGE):
            length = min(PAGE, size - position)
            reply = fcntl.fcntl(file, 65, struct.pack("=Iqq", 0, length, position))
            _, available, physical = struct.unpack("=Iqq", reply)
            assert available >= length and physical >= 0
            rows.append(physical)
    return rows


def physical_control(root, run):
    a, b, c, d = (root / f"control-{i}" for i in range(4))
    try:
        raw = random.Random(11).randbytes(256 << 10)
        a.write_bytes(raw)
        b.write_bytes(raw)
        clone(a, c)
        run("sync", root)
        left, separate, copied = map_pages(a), map_pages(b), map_pages(c)
        assert left == copied and set(left).isdisjoint(separate)
        with c.open("r+b", buffering=0) as file:
            assert os.pwrite(file.fileno(), b"x" * PAGE, PAGE) == PAGE
            os.fsync(file.fileno())
        after = map_pages(c)
        assert after[1] != left[1] and sum(x == y for x, y in zip(after, left)) > len(left) // 2
        try:
            mutate_clone(a, d, git_id(raw))
        except Ineligible:
            refused = True
        else:
            refused = False
        assert refused and not d.exists() and a.read_bytes() == raw
        return dict(pages=len(left), unchanged_after_edit=sum(x == y for x, y in zip(after, left)),
                    known_clone_match=True, independent_file_disjoint=True, random_prefix_refused=True)
    finally:
        for path in (a, b, c, d):
            path.unlink(missing_ok=True)


def prepare(args):
    assert hashlib.sha256(args.bundle.read_bytes()).hexdigest() == BUNDLE_SHA
    target = args.output.resolve()
    target.mkdir()
    with tempfile.TemporaryDirectory(dir=target, prefix="repo-") as folder:
        repo = Path(folder)
        command = lambda *git: subprocess.check_output([args.git, "-C", repo, *git])
        command("clone", "-qb", "main", "--bare", str(args.bundle.resolve()), ".")
        assert command("rev-parse", "main^{tree}").decode().strip() == TREE
        assets = []
        for line in command("ls-tree", "-lrz", "main").split(b"\0"):
            if not line:
                continue
            entry, path = line.split(b"\t", 1)
            mode, kind, oid, size = entry.decode().split()
            if kind == "blob" and mode == "100644" and path.endswith((b".ts", b".tsx")):
                assets.append((int(size), oid, path.decode()))
        records = []
        for size, oid, path in sorted(assets, reverse=True)[:args.count]:
            content = command("cat-file", "blob", oid)
            assert len(content) == size and git_id(content) == oid
            plan(content)
            name = f"{oid}.ts"
            (target / name).write_bytes(content)
            records.append(dict(name=name, source_path=path, oid=oid, logical_bytes=size,
                                sha256=hashlib.sha256(content).hexdigest()))
    (target / "assets.json").write_text(json.dumps(records, indent=2) + "\n")


def trial(args, image, assets, arm):
    link_count = args.worktrees
    root = image.mount
    git_env = dict(HOME=str(root), PATH="/opt/homebrew/bin:/usr/bin:/bin", LC_ALL="C",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
                   GIT_AUTHOR_EMAIL="fixture@example.invalid", GIT_COMMITTER_EMAIL="fixture@example.invalid",
                   GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")

    def sync(path):
        if LIB.sync_volume_np(os.fsencode(path), 1):
            raise OSError(ctypes.get_errno(), "sync_volume_np")

    def git(directory, *argv, **kwargs):
        return subprocess.run([args.git, "-C", directory, *argv], env=git_env, stdin=kwargs.get("stdin"),
                              input=kwargs.get("input"), stdout=kwargs.get("stdout", subprocess.PIPE),
                              stderr=subprocess.PIPE, timeout=90, check=True).stdout

    def used():
        sync(root)
        return image.settled()

    (root / ".metadata_never_index").touch()
    control = physical_control(root, lambda _, path: sync(path))
    baseline = used()
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-qb", "main", "--object-format=sha1")
    for record in assets:
        data = (args.assets / record["name"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == record["sha256"]
        (repo / record["name"]).write_bytes(data)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Public source assets")
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    start = time.perf_counter_ns()
    audits = []
    packdir = repo / ".git/objects/pack"
    if arm == "stock":
        git(repo, "repack", "-ad")
    else:
        ids = {a["oid"] for a in assets}
        native_list = git(repo, "rev-list", "--objects", "--all").decode().splitlines()
        remaining = [line.split()[0] for line in native_list if line.split()[0] not in ids]
        assert len(remaining) == 2
        temp = root / "metadata.pack"
        with temp.open("wb") as output:
            git(repo, "pack-objects", "--stdout", input=("\n".join(remaining) + "\n").encode(), stdout=output)
        identifier = git(repo, "index-pack", "--strict", temp).decode().strip()
        temp.rename(packdir / f"pack-{identifier}.pack")
        temp.with_suffix(".idx").rename(packdir / f"pack-{identifier}.idx")
        for asset in assets:
            source = repo / asset["name"]
            pending = root / "pending.pack"
            metrics = mutate_clone(source, pending, asset["oid"])
            identifier = git(repo, "index-pack", "--strict", pending).decode().strip()
            prior_inode = pending.stat().st_ino
            indexed = packdir / f"pack-{identifier}.pack"
            pending.rename(indexed)
            pending.with_suffix(".idx").rename(indexed.with_suffix(".idx"))
            assert indexed.stat().st_ino == prior_inode
            entries = git(repo, "verify-pack", "-v", indexed.with_suffix(".idx")).decode().splitlines()
            entries = [line.split() for line in entries if len(line.split()[0]) == 40]
            assert len(entries) == 1 and entries[0][0:2] == [asset["oid"], "blob"]
            sync(root)
            src_map, pack_map = map_pages(source), map_pages(indexed)
            expected = {page for off, length in metrics.pop("unchanged_ranges")
                        for page in range(off // PAGE, (off + length) // PAGE)}
            matched = {page for page in range(min(len(src_map), len(pack_map)))
                       if src_map[page] == pack_map[page]}
            assert matched and matched <= expected, (asset["source_path"], len(matched), len(expected))
            lost = Counter(page % (STRIPE // PAGE) for page in expected - matched)
            audits.append(dict(oid=asset["oid"], pages_compared=min(len(src_map), len(pack_map)),
                               unchanged_full_pages=len(expected), physical_matches=len(matched),
                               unchanged_pages_not_shared_by_stripe_position=dict(sorted(lost.items())),
                               pack_and_index_renamed=True, **metrics))
    git(repo, "prune-packed")
    assert not list((repo / ".git/objects").glob("??/*"))
    assert not git(repo, "fsck", "--full", "--strict")
    pack_ms = (time.perf_counter_ns() - start) / 1e6
    packed = sorted(packdir.glob("*.pack"))
    packs = [dict(logical_bytes=p.stat().st_size, index_bytes=p.with_suffix(".idx").stat().st_size,
                  sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in packed]
    linked = []
    start = time.perf_counter_ns()
    for i in range(link_count):
        path = root / f"linked-{i}"
        git(repo, "worktree", "add", "-q", "--no-checkout", "--detach", path, "HEAD")
        for asset in assets:
            clone(repo / asset["name"], path / asset["name"])
        git(path, "read-tree", "HEAD")
        assert not git(path, "status", "--porcelain=v1")
        linked.append(path)
    checkout_ms = (time.perf_counter_ns() - start) / 1e6
    retained = used()

    for tree in [repo, *linked]:
        assert git(tree, "rev-parse", "HEAD").decode().strip() == head
        assert not git(tree, "status", "--porcelain=v1")
        for asset in assets:
            path = tree / asset["name"]
            assert git_id(path.read_bytes()) == asset["oid"]
            if tree != repo:
                assert map_pages(path) == map_pages(repo / asset["name"])
    asset = assets[0]
    name = asset["name"]
    with (linked[-1] / name).open("r+b") as stream:
        stream.seek(PAGE)
        data = stream.read(1)
        stream.seek(PAGE)
        stream.write(bytes([data[0] ^ 1]))
    assert git(linked[-1], "status", "--porcelain=v1") == f" M {name}\n".encode()
    for other in [repo, *linked[:-1]]:
        assert git_id((other / name).read_bytes()) == asset["oid"]
        assert not git(other, "status", "--porcelain=v1")
    assert git_id(git(repo, "cat-file", "blob", asset["oid"])) == asset["oid"]
    assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in packed] == [p["sha256"] for p in packs]
    assert not git(repo, "fsck", "--full", "--strict")
    return dict(arm=arm, whole_volume_bytes_above_baseline=retained - baseline, baseline_bytes=baseline,
                retained_bytes=retained, packs=packs, shared_pack_audit=audits, physical_control=control,
                pack_setup_ms=pack_ms, linked_setup_ms=checkout_ms,
                same_git_objects_clean_status_and_isolated_edit=True, no_loose_objects_after_pack_install=True)


def verify(args):
    assert os.uname().sysname == "Darwin" and os.uname().machine == "arm64"
    assets = json.loads((args.assets / "assets.json").read_text())
    helper = runpy.run_path(str(args.image_helper))
    result = dict(status="RUNNING", results=[], assets=assets, linked_worktrees=args.worktrees, git_tree=TREE,
                  git=subprocess.check_output([args.git, "--version"], text=True).strip(),
                  model=subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.model"], text=True).strip(),
                  filesystem="APFS",
                  macos=subprocess.check_output(["/usr/bin/sw_vers", "-productVersion"], text=True).strip())
    order = ("aligned", "stock") if args.reverse else ("stock", "aligned")
    for arm in order:
        print(arm, flush=True)
        with tempfile.TemporaryDirectory(dir=args.scratch, prefix=f"apfs-{arm}-") as base:
            image = helper["Image"](Path(base))
            try:
                image.attach()
                result["results"].append(trial(args, image, assets, arm))
            finally:
                image.detach()
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    result["status"] = "COMPLETE"
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    extract = sub.add_parser("prepare")
    extract.add_argument("--bundle", type=Path, required=True)
    extract.add_argument("--output", type=Path, required=True)
    extract.add_argument("--git", default="/usr/bin/git")
    extract.add_argument("--count", type=int, choices=range(2, 9), default=4)
    extract.set_defaults(main=prepare)
    check = sub.add_parser("verify")
    for name in ("assets", "scratch", "output", "image-helper"):
        check.add_argument("--" + name, type=Path, required=True)
    check.add_argument("--git", default="/opt/homebrew/bin/git")
    check.add_argument("--worktrees", type=int, choices=(4, 12), default=4)
    check.add_argument("--reverse", action="store_true")
    check.set_defaults(main=verify)
    args = parser.parse_args()
    if args.main == verify:
        LIB = ctypes.CDLL(None, use_errno=True)
    args.main(args)
