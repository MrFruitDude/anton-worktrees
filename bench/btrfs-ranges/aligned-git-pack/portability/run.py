"""Generate a public synthetic fixture and verify native Git consumes both pack formats."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import tempfile
import time

ASSETS = ("a.bin", "b.bin")
SIZE = 8 << 20
ORDERS = (("stock", "aligned"), ("aligned", "stock")) * 2


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Git:
    def __init__(self, executable, home):
        self.executable = executable
        self.env = dict(HOME=str(home), PATH="/opt/homebrew/bin:/usr/bin:/bin", LC_ALL="C",
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                        GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
                        GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
                        GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
                        GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_EMAIL="fixture@example.invalid")

    def run(self, repo, *args, **kwargs):
        return subprocess.run([self.executable, "-C", repo, *args], env=self.env,
                              stdout=kwargs.pop("stdout", subprocess.PIPE), stderr=subprocess.PIPE,
                              check=True, **kwargs).stdout

    def text(self, repo, *args):
        return self.run(repo, *args).decode().strip()


def measure(fn):
    start = time.perf_counter_ns()
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    value = fn()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(wall_ms=(time.perf_counter_ns() - start) / 1e6,
                cpu_ms=(after.ru_utime - cpu.ru_utime + after.ru_stime - cpu.ru_stime) * 1000), value


def write_pack(git, source, pack, objects=None):
    with pack.open("wb") as stream:
        if objects is None:
            git.run(source, "pack-objects", "--all", "--stdout", stdout=stream)
        else:
            git.run(source, "pack-objects", "--stdout", stdout=stream,
                    input=("".join(oid + "\n" for oid in objects)).encode())


def fixture(git, root):
    source = root / "source"
    source.mkdir()
    git.run(source, "init", "-qb", "main", "--object-format=sha1")
    payloads = {}
    for index, name in enumerate(ASSETS):
        path = source / name
        path.write_bytes(random.Random(6201 + index).randbytes(SIZE))
        payloads[name] = dict(sha256=sha(path), bytes=SIZE)

    note = source / "notes.txt"
    note.write_text("A small compressible note accompanies two large synthetic binary assets.\n" * 1024)
    (source / "asset-link").symlink_to("a.bin")
    (source / "run.sh").write_text("#!/bin/sh\nprintf 'fixture\\n'\n")
    (source / "run.sh").chmod(0o755)
    git.run(source, "add", ".")
    git.run(source, "commit", "-qm", "Fixture")
    first = git.text(source, "rev-parse", "HEAD")
    with note.open("a") as stream:
        stream.write("Second revision, same binary assets.\n")
    git.run(source, "commit", "-qam", "Change only the note")
    second = git.text(source, "rev-parse", "HEAD")
    for name, record in payloads.items():
        record["oid"] = git.text(source, "rev-parse", f"{second}:{name}")
    lines = git.text(source, "cat-file", "--batch-all-objects",
                     "--batch-check=%(objectname) %(objecttype) %(objectsize)").splitlines()
    oids = {str(line.split()[0]) for line in lines}
    assert len(oids) == len(lines)
    selected = {item["oid"] for item in payloads.values()}
    return source, payloads, (first, second), lines, sorted(oids - selected)


def prepare(args):
    root = args.output.resolve()
    root.mkdir()
    source, assets, commits, objects, common = fixture(Git(args.git, root), root)
    manifest = root / "producer.tsv"
    manifest.write_text("".join(f"{record['oid']}\t{source / name}\n"
                                for name, record in assets.items()))
    aligned = root / "aligned.pack"
    spans = subprocess.check_output([args.producer.resolve(), aligned, manifest], text=True)
    inspected = []
    by_oid = {record["oid"]: name for name, record in assets.items()}
    with aligned.open("rb") as packed:
        for line in spans.splitlines():
            oid, *fields = line.split("\t")
            packed_offset, asset_offset, length = map(int, fields)
            assert length > 0 and all(n % 4096 == 0 for n in (packed_offset, asset_offset, length))
            packed.seek(packed_offset)
            with (source / by_oid[oid]).open("rb") as asset:
                asset.seek(asset_offset)
                assert packed.read(length) == asset.read(length)
            inspected.append(dict(asset=by_oid[oid], packed_offset=packed_offset,
                                  asset_offset=asset_offset, bytes=length))
    assert set(by_oid.values()) == {span["asset"] for span in inspected}
    result = dict(assets=assets, commits=commits, objects=objects, metadata_oids=common,
                  aligned_pack_sha256=sha(aligned), spans=inspected,
                  producer_sha256=sha(args.producer), producer_os=os.uname().sysname)
    (root / "manifest.json").write_text(json.dumps(result, indent=2) + "\n")
    manifest.unlink()


def install(git, repo, pack):
    with pack.open("rb") as stream:
        report = git.run(repo, "index-pack", "--stdin", "--strict", stdin=stream).decode()
    pack_name = "pack-" + report.split()[-1]
    dest = repo / ".git/objects/pack" / f"{pack_name}.pack"
    assert sha(dest) == sha(pack)
    git.run(repo, "verify-pack", "-v", dest.with_suffix(".idx"))
    return dest


def trial(args, root, arm, expected, packs):
    git = Git(args.git, root)
    source = root / "source"
    source.mkdir()
    git.run(source, "init", "-qb", "main", "--object-format=sha1")
    costs = {}
    costs["install_strict_and_verify"], stored = measure(
        lambda: [install(git, source, pack) for pack in packs[arm]])
    assert not list((source / ".git/objects").glob("??/*"))
    git.run(source, "update-ref", "refs/heads/main", expected["commits"][1])
    first, second = expected["commits"]
    assert git.text(source, "rev-parse", "HEAD^") == first
    assert git.text(source, "cat-file", "--batch-all-objects",
                    "--batch-check=%(objectname) %(objecttype) %(objectsize)").splitlines() == expected["objects"]
    pack_sizes = [p.stat().st_size for p in stored]
    index_sizes = [p.with_suffix(".idx").stat().st_size for p in stored]
    digests = [sha(p) for p in stored]
    names = list(expected["assets"])
    oid_list = "".join(expected["assets"][name]["oid"] + "\n" for name in names).encode()
    for _ in range(3):
        with open(os.devnull, "wb") as sink:
            stats, _ = measure(lambda: git.run(source, "cat-file", "--batch", input=oid_list, stdout=sink))
        costs.setdefault("cat_file_batch", []).append(stats)
    for name, record in expected["assets"].items():
        assert git.text(source, "rev-parse", f"HEAD:{name}") == record["oid"]
        data = git.run(source, "cat-file", "blob", record["oid"])
        assert hashlib.sha256(data).hexdigest() == record["sha256"]
    costs["fsck"], _ = measure(lambda: git.run(source, "fsck", "--full", "--strict"))
    costs["checkout"], _ = measure(lambda: git.run(source, "reset", "--hard", "HEAD"))
    linked = root / "linked"
    costs["worktree_add"], _ = measure(lambda: git.run(source, "worktree", "add", "-q", "--detach", linked, first))
    assert git.text(linked, "rev-parse", "HEAD") == first
    assert git.text(source, "status", "--porcelain") == git.text(linked, "status", "--porcelain") == ""
    assert os.readlink(linked / "asset-link") == "a.bin"
    assert (linked / "run.sh").stat().st_mode & 0o111 == 0o111
    assert (source / "notes.txt").read_text().endswith("Second revision, same binary assets.\n")
    assert not (linked / "notes.txt").read_text().endswith("Second revision, same binary assets.\n")
    for path in (source, linked):
        assert {name: sha(path / name) for name in names} == {name: v["sha256"] for name, v in expected["assets"].items()}
    modified = linked / "a.bin"
    with modified.open("r+b") as stream:
        first_byte = stream.read(1)
        stream.seek(0)
        stream.write(bytes([first_byte[0] ^ 1]))
    assert git.text(linked, "status", "--porcelain") == "M a.bin"
    assert git.text(source, "status", "--porcelain") == ""
    assert sha(source / "a.bin") == expected["assets"]["a.bin"]["sha256"]
    assert [sha(p) for p in stored] == digests
    git.run(linked, "restore", "a.bin")
    assert sha(modified) == expected["assets"]["a.bin"]["sha256"]
    assert git.text(linked, "status", "--porcelain") == ""
    costs["repack"], _ = measure(lambda: git.run(source, "repack", "-ad"))
    git.run(source, "fsck", "--full", "--strict")
    assert git.text(source, "rev-parse", "HEAD") == second
    assert git.text(linked, "rev-parse", "HEAD") == first
    after = list((source / ".git/objects/pack").glob("*.pack"))
    assert len(after) == 1
    assert git.text(source, "cat-file", "--batch-all-objects",
                    "--batch-check=%(objectname) %(objecttype) %(objectsize)").splitlines() == expected["objects"]
    for name, record in expected["assets"].items():
        assert hashlib.sha256(git.run(source, "cat-file", "blob", record["oid"])).hexdigest() == record["sha256"]
    repacked_bytes, repacked_sha = after[0].stat().st_size, sha(after[0])
    recompression = {}
    if not args.default_repack_only:
        costs["repack_recompress"], _ = measure(lambda: git.run(source, "repack", "-ad", "-F"))
        git.run(source, "fsck", "--full", "--strict")
        (recompressed,) = (source / ".git/objects/pack").glob("*.pack")
        assert git.text(source, "cat-file", "--batch-all-objects",
                        "--batch-check=%(objectname) %(objecttype) %(objectsize)").splitlines() == expected["objects"]
        recompression.update(recompressed_bytes=recompressed.stat().st_size,
                             recompressed_sha256=sha(recompressed))
    git.run(source, "worktree", "remove", linked)
    assert not linked.exists()
    return dict(arm=arm, pack_bytes=pack_sizes, index_bytes=index_sizes, pack_sha256=digests,
                repacked_bytes=repacked_bytes, repacked_sha256=repacked_sha,
                exact_objects_and_checkout_bytes=True, linked_edit_isolated=True,
                strict_index_pack_and_fsck_before_and_after_repack=True, costs=costs, **recompression)


def verify(args):
    artifacts = args.artifacts.resolve()
    expected = json.loads((artifacts / "manifest.json").read_text())
    assert sha(artifacts / "aligned.pack") == expected["aligned_pack_sha256"]
    model = subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.model"], text=True).strip()
    device = subprocess.check_output(["/bin/df", "-P", args.scratch], text=True).splitlines()[-1].split()[0]
    info = subprocess.check_output(["/usr/sbin/diskutil", "info", device], text=True)
    assert os.uname().sysname == "Darwin" and "APFS" in info
    result = dict(status="RUNNING", orders=ORDERS, model=model, filesystem="APFS",
                  os=subprocess.check_output(["/usr/bin/sw_vers", "-productVersion"], text=True).strip(),
                  git=subprocess.check_output([args.git, "--version"], text=True).strip(), fixture=expected,
                  trials=[])

    def save():
        stage = args.output.with_suffix(".tmp")
        stage.write_text(json.dumps(result, indent=2) + "\n")
        stage.replace(args.output)

    save()
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="pack-prepare-") as folder:
        root = Path(folder)
        git = Git(args.git, root)
        source, assets, commits, objects, metadata_oids = fixture(git, root)
        assert assets == expected["assets"] and list(commits) == expected["commits"]
        assert objects == expected["objects"] and metadata_oids == expected["metadata_oids"]
        stock, metadata, stock_blobs = (root / p for p in ("stock.pack", "metadata.pack", "stock-blobs.pack"))
        write_pack(git, source, stock)
        write_pack(git, source, metadata, metadata_oids)
        write_pack(git, source, stock_blobs, [a["oid"] for a in assets.values()])
        packs = {"stock": [stock], "aligned": [artifacts / "aligned.pack", metadata]}
        result["stock_blob_pack_bytes"] = stock_blobs.stat().st_size
        for block, order in enumerate(ORDERS, 1):
            for arm in order:
                print(block, arm, flush=True)
                with tempfile.TemporaryDirectory(dir=args.scratch, prefix=f"pack-{arm}-") as target:
                    row = trial(args, Path(target), arm, expected, packs)
                result["trials"].append(dict(block=block, **row))
                save()
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    setup = sub.add_parser("prepare")
    setup.add_argument("--output", type=Path, required=True)
    setup.add_argument("--producer", type=Path, required=True)
    setup.add_argument("--git", default="/usr/bin/git")
    setup.set_defaults(main=prepare)
    test = sub.add_parser("verify")
    for name in ("artifacts", "scratch", "output"):
        test.add_argument("--" + name, type=Path, required=True)
    test.add_argument("--git", default="/opt/homebrew/bin/git")
    test.add_argument("--default-repack-only", action="store_true")
    test.set_defaults(main=verify)
    args = parser.parse_args()
    args.main(args)
