"""Qualify same-path sharing across real revisions on disposable native Btrfs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import runpy
import stat
import subprocess
import tempfile

CAP = runpy.run_path(str(Path(__file__).resolve().parents[1] / "capacity.py"))
PAGE = CAP["PAGE"]
PAGES = 180
B_DUPLICATES = 32
NAME = "asset.bin"
GIT = "/usr/bin/git"


def edit_pages(data, pages):
    result = bytearray(data)
    for page in pages:
        result[page * PAGE: (page + 1) * PAGE] = random.Random(410 + page).randbytes(PAGE)
    return bytes(result)


def test(root, writer, consumer):
    env = dict(HOME=str(root), PATH="/usr/bin:/bin", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
               GIT_AUTHOR_EMAIL="fixture@example.invalid", GIT_COMMITTER_EMAIL="fixture@example.invalid",
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    source = root / "source"
    source.mkdir()

    def invoke(*args, check=True, **kwargs):
        return subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              check=check, timeout=120, **kwargs)

    def git(repo, *args, **kwargs):
        return invoke(GIT, "-C", repo, *args, **kwargs).stdout.decode()

    invoke("chattr", "+m", root)
    git(source, "init", "-qb", "main", "--object-format=sha1")
    path = source / NAME
    base = random.Random(721).randbytes(PAGE * PAGES)
    variants = dict(A=base, B=edit_pages(base, (9, 10, 11, 45, 46)),
                    C=edit_pages(base, (27, 28, 29, 101, 102, 103)))
    other = source / "other.bin"
    other.write_bytes(edit_pages(variants["B"], (80,)))
    git(source, "add", other.name)
    oids, commits = {}, {}
    for key, data in variants.items():
        path.write_bytes(data)
        path.chmod(0o755 if key == "B" else 0o644)
        git(source, "add", NAME)
        git(source, "commit", "-qm", f"Revision {key}")
        commits[key] = git(source, "rev-parse", "HEAD").strip()
        oids[key] = git(source, "rev-parse", f"HEAD:{NAME}").strip()
    assert len(set(oids.values())) == 3
    git(source, "switch", "-q", "--detach", commits["A"])

    checkouts = {"source": (source, "A")}
    for label, key in [("base-checkout", "A"), ("variant-b", "B"), ("variant-c", "C"),
                       ("dirty", "B"), ("unrelated", "B"), ("symlink", "B"), ("short", "C"),
                       *((f"batch-{index}", "B") for index in range(B_DUPLICATES))]:
        linked = root / label
        git(source, "worktree", "add", "-q", "--detach", linked, commits[key])
        assert git(linked, "status", "--porcelain=v1") == ""
        checkouts[label] = (linked, key)

    chosen = root / "chosen.tsv"
    chosen.write_text(f"{oids['A']}\t{path}\n")
    generated = root / "aligned.pack"
    bound = root / "spans.tsv"
    bound.write_bytes(invoke(writer, "--bind-map", generated, chosen).stdout)
    first, *spans = bound.read_text().splitlines()
    assert first == "anton-pack-spans-v1\t" + generated.read_bytes()[-20:].hex()
    covered = {}
    for line in spans:
        oid, *raw = line.split("\t")
        start, offset, length = map(int, raw)
        assert oid == oids["A"]
        for step in range(0, length, PAGE):
            covered[(offset + step) // PAGE] = start + step
    assert sorted(covered) == list(range(PAGES))
    with generated.open("rb") as stream:
        installed = git(source, "index-pack", "--stdin", "--strict", stdin=stream).split()[-1]
    pack = source / ".git/objects/pack" / f"pack-{installed}.pack"
    pack_hash = CAP["sha"](pack)
    assert pack_hash == CAP["sha"](generated)
    git(source, "prune-packed")
    git(source, "fsck", "--full", "--strict")

    external = root / "external"
    external.write_bytes(variants["B"])
    symlink = checkouts["symlink"][0] / NAME
    symlink.unlink()
    symlink.symlink_to(external)
    dirty = checkouts["dirty"][0] / NAME
    dirty.write_bytes(edit_pages(variants["B"], (50, 51)))
    unrelated = checkouts["unrelated"][0] / NAME
    unrelated.write_bytes(random.Random(811).randbytes(PAGE * PAGES))
    short = checkouts["short"][0] / NAME
    with short.open("r+b") as stream:
        stream.truncate(PAGE * (PAGES - 1))

    contents, modes, inode, status = {}, {}, {}, {}
    for label, (folder, key) in checkouts.items():
        target = folder / NAME
        info = target.lstat()
        inode[label] = info.st_ino
        modes[label] = (info.st_mode, info.st_mtime_ns)
        status[label] = git(folder, "status", "--porcelain=v1")
        if target.is_symlink():
            assert os.readlink(target) == str(external)
        else:
            contents[label] = target.read_bytes()
        assert git(folder, "rev-parse", "HEAD").strip() == commits[key]

    mapped_pieces = CAP["mapped_pieces"]
    maps = CAP["maps"]
    origin = maps(pack)
    origin_pages = [mapped_pieces(origin, covered[p], PAGE) for p in range(PAGES)]

    def shared_pages(target):
        dest = maps(target)
        return [p for p in range(target.stat().st_size // PAGE)
                if mapped_pieces(dest, p * PAGE, PAGE) == origin_pages[p]]

    def verify_outputs():
        for label, (folder, _) in checkouts.items():
            target = folder / NAME
            info = target.lstat()
            assert (info.st_mode, info.st_mtime_ns) == modes[label] and info.st_ino == inode[label]
            assert git(folder, "status", "--porcelain=v1") == status[label]
            if target.is_symlink():
                assert os.readlink(target) == str(external)
            else:
                assert target.read_bytes() == contents[label]
        assert external.read_bytes() == variants["B"]
        assert CAP["sha"](pack) == pack_hash
        git(source, "fsck", "--full", "--strict")

    commands = []
    with (checkouts["variant-c"][0] / NAME).open("rb", buffering=0) as descriptor:
        assert os.pread(descriptor.fileno(), len(base), 0) == variants["C"]
        exact = json.loads(invoke(consumer, pack, bound, source).stdout)
        commands.append(["aligned-share", "PACK", "SPANS", "REPO"])
        assert "related" not in exact and exact["files"] == 2
        assert exact["accepted"] == len(base) * 2
        assert all(shared_pages(checkouts[label][0] / NAME) == []
                   for label in ("variant-b", "variant-c", "dirty", "unrelated", "short"))
        verify_outputs()

        wrong = root / "wrong.tsv"
        wrong.write_text("anton-pack-spans-v1\t" + "0" * 40 + "\n" + "\n".join(spans) + "\n")
        denied = invoke(consumer, "--related", pack, wrong, source, check=False)
        commands.append(["aligned-share", "--related", "PACK", "WRONG_MAP", "REPO"])
        assert denied.returncode and b"map does not identify this pack" in denied.stderr
        assert shared_pages(checkouts["variant-b"][0] / NAME) == []

        result = json.loads(invoke(consumer, "--related", pack, bound, source).stdout)
        commands.append(["aligned-share", "--related", "PACK", "SPANS", "REPO"])
        assert os.pread(descriptor.fileno(), len(base), 0) == variants["C"]
        verify_outputs()

    assert shared_pages(checkouts["variant-b"][0] / other.name) == []
    related = result["related"]
    counts = {}
    for label, data in contents.items():
        target = checkouts[label][0] / NAME
        equal = [index for index in range(len(data) // PAGE)
                 if data[index * PAGE:(index + 1) * PAGE] == base[index * PAGE:(index + 1) * PAGE]]
        actual = shared_pages(target)
        assert actual == (equal if label != "short" else []), (label, actual, equal)
        counts[label] = dict(shared_pages=len(actual), differing_pages=len(data) // PAGE - len(equal),
                             git_status=status[label].strip(), mode=oct(stat.S_IMODE(target.stat().st_mode)))
    assert counts["variant-b"]["shared_pages"] == PAGES - 5
    assert counts["variant-c"]["shared_pages"] == PAGES - 6
    assert counts["dirty"]["shared_pages"] == PAGES - 7
    assert counts["unrelated"]["shared_pages"] == counts["short"]["shared_pages"] == 0
    assert related["files"] == B_DUPLICATES + 4 and related["skipped_paths"] == 2
    assert related["accepted"] == sum(value["shared_pages"] for label, value in counts.items()
                                      if label not in {"source", "base-checkout"}) * PAGE
    assert related["submitted"] == related["files"] * len(base) + related["retry_pages"] * PAGE
    assert related["retry_pages"] <= related["files"] * 128
    assert related["skipped_retry_pages"] >= PAGES - 128
    assert 0 < related["retry_accepted"] <= related["accepted"]
    assert not related["failed_ranges"]

    # Reverse the manifest order to make choosing the smaller OID observable.
    chosen.write_text(f"{oids['B']}\t{checkouts['variant-b'][0] / NAME}\n{oids['A']}\t{path}\n")
    combined = root / "two-donors.pack"
    combined_map = root / "two-donors.tsv"
    combined_map.write_bytes(invoke(writer, "--bind-map", combined, chosen).stdout)
    short_maps = {oid: {} for oid in (oids["A"], oids["B"])}
    _, *combined_spans = combined_map.read_text().splitlines()
    for row in combined_spans:
        oid, *raw = row.split("\t")
        start, offset, length = map(int, raw)
        for step in range(0, length, PAGE):
            short_maps[oid][(offset + step) // PAGE] = start + step
    with combined.open("rb") as stream:
        id = git(source, "index-pack", "--stdin", "--strict", stdin=stream).split()[-1]
    combined = source / ".git/objects/pack" / f"pack-{id}.pack"
    commands.append(["aligned-share", "--related", "TWO_DONOR_PACK", "OTHER_PACK_MAP", "REPO"])
    denied = invoke(consumer, "--related", combined, bound, source, check=False)
    assert denied.returncode and b"map does not identify this pack" in denied.stderr
    assert len(shared_pages(checkouts["variant-c"][0] / NAME)) == PAGES - 6
    commands.append(["aligned-share", "--related", "TWO_DONOR_PACK", "TWO_DONOR_SPANS", "REPO"])
    choice_report = json.loads(invoke(consumer, "--related", combined, combined_map, source).stdout)
    assert choice_report["related"]["files"] == 1
    picked = min(oids["A"], oids["B"])
    assert picked == oids["A"]
    combined_edges = maps(combined)
    typical_c = maps(checkouts["variant-c"][0] / NAME)
    for page in range(PAGES):
        start = page * PAGE
        expected = variants["C"][start:start + PAGE] == variants["A"][start:start + PAGE]
        actual = mapped_pieces(typical_c, start, PAGE) == mapped_pieces(combined_edges, short_maps[picked][page], PAGE)
        assert actual == expected
    verify_outputs()
    return dict(revisions=commits, object_ids=oids, representative_asset_sha256=hashlib.sha256(base).hexdigest(),
                stable_choice=dict(manifest_order=[oids["B"], oids["A"]], chosen_oid=picked,
                                   physical_addresses_match=True, pack_sha256=CAP["sha"](combined), report=choice_report),
                pack_sha256=pack_hash, exact=exact, with_related=result, commands=commands, file_results=counts,
                index_pack_strict_and_full_fsck=True, modes_mtimes_inode_status_preserved=True,
                descriptor_read_before_and_after=True, symlink_skipped_and_target_intact=True,
                wrong_map_rejected_before_sharing=True, short_destination_skipped=True,
                nonmatching_relative_path_skipped=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("writer", "consumer", "scratch", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    root = args.scratch.resolve(strict=True)
    assert subprocess.check_output(["findmnt", "-n", "-T", root, "-o", "FSTYPE"], text=True).strip() == "btrfs"
    assert os.statvfs(root).f_frsize == PAGE
    writer, consumer = args.writer.resolve(strict=True), args.consumer.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=root, prefix="related-") as folder:
        result = test(Path(folder), writer, consumer)
    result.update(status="COMPLETE", filesystem="Btrfs", kernel=os.uname().release,
                  writer_sha256=CAP["sha"](writer), consumer_sha256=CAP["sha"](consumer),
                  git=subprocess.check_output([GIT, "--version"], text=True).strip())
    args.output.write_text(json.dumps(result, indent=2) + "\n")
