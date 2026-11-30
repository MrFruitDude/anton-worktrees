"""Check the lifetime of aligned REF_DELTA backing blobs on native macOS Git."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import time

PAGE = 4096
MARKER = b"\0Anton aligned Git base\0"
ARMS = {
    "gc_default": ("gc",),
    "repack_default": ("repack", "-ad"),
    "repack_recompress": ("repack", "-ad", "-F"),
    "gc_prune_now": ("gc", "--prune=now"),
}


def helpers(path):
    module = runpy.run_path(str(path))
    module["fixture"].__globals__["SIZE"] = 1 << 20
    return module


def make_fixture(base, git, root):
    repo, assets, commits, original_objects, native_oids = base["fixture"](git, root)
    for filename, item in assets.items():
        payload = (repo / filename).read_bytes()
        addon = payload + MARKER + item["oid"].encode()
        item["base_oid"] = hashlib.sha1(f"blob {len(addon)}\0".encode() + addon).hexdigest()
        item["base_sha256"] = hashlib.sha256(addon).hexdigest()
    return repo, dict(assets=assets, commits=list(commits), original_objects=original_objects,
                      native_oids=native_oids)


def prepare(args, base):
    root = args.output.resolve()
    root.mkdir()
    git = base["Git"](args.git, root)
    repo, fixture = make_fixture(base, git, root)
    request = root / "delta-input.tsv"
    request.write_text("".join(f"{row['oid']}\t{repo / name}\n" for name, row in fixture["assets"].items()))
    pack = root / "delta.pack"
    stdout = subprocess.check_output([args.producer.resolve(), "--delta-base", pack, request], text=True)
    entries = []
    asset_by_oid = {record["oid"]: name for name, record in fixture["assets"].items()}
    with pack.open("rb") as packed:
        assert packed.read(12) == b"PACK\x00\x00\x00\x02\x00\x00\x00\x04"
        for line in stdout.splitlines():
            oid, packed_offset, work_offset, length = line.split("\t")
            name = asset_by_oid[oid]
            range_values = list(map(int, (packed_offset, work_offset, length)))
            assert all(value % PAGE == 0 for value in range_values)
            packed_offset, work_offset, length = range_values
            assert length > 0
            packed.seek(packed_offset)
            with (repo / name).open("rb") as src:
                src.seek(work_offset)
                assert packed.read(length) == src.read(length)
            entries.append(dict(name=name, packed_offset=packed_offset, work_offset=work_offset, length=length))
    for name, item in fixture["assets"].items():
        assert sum(row["length"] for row in entries if row["name"] == name) == item["bytes"]
    result = dict(fixture=fixture, delta_sha256=base["sha"](pack), spans=entries,
                  producer_sha256=base["sha"](args.producer))
    (root / "manifest.json").write_text(json.dumps(result, indent=2) + "\n")
    request.unlink()


def snapshot(base, git, repo, fixture, manifest, original_pack, source_assets):
    fsck = git.text(repo, "fsck")
    strict = git.text(repo, "fsck", "--full", "--strict")
    reachable = {line.split()[0] for line in git.text(repo, "rev-list", "--objects", "--all").splitlines()}
    original = {row.split()[0] for row in fixture["original_objects"]}
    assert reachable == original
    table = git.text(repo, "cat-file", "--batch-all-objects",
                     "--batch-check=%(objectname) %(objecttype) %(objectsize)").splitlines()
    present = {line.split()[0] for line in table}
    helpers = {row["base_oid"] for row in fixture["assets"].values()}
    assert original <= present <= original | helpers
    helper_content = {}
    for item in fixture["assets"].values():
        data = git.run(repo, "cat-file", "blob", item["oid"])
        assert hashlib.sha256(data).hexdigest() == item["sha256"]
        if item["base_oid"] in present:
            helper = git.run(repo, "cat-file", "blob", item["base_oid"])
            assert hashlib.sha256(helper).hexdigest() == item["base_sha256"]
            helper_content[item["base_oid"]] = True
    packs = sorted((repo / ".git/objects/pack").glob("*.pack"))
    entries = {}
    payload_pages = {
        hashlib.sha256(payload[pos:pos + PAGE]).digest()
        for payload in source_assets.values() for pos in range(0, len(payload), PAGE)
    }
    aligned = set()
    original_offsets = 0
    for pack in packs:
        data = pack.read_bytes()
        for offset in range(PAGE, len(data) - PAGE + 1, PAGE):
            checksum = hashlib.sha256(data[offset:offset + PAGE]).digest()
            if checksum in payload_pages:
                aligned.add(checksum)
        for row in manifest["spans"]:
            start, length, work = row["packed_offset"], row["length"], row["work_offset"]
            if data[start:start + length] == source_assets[row["name"]][work:work + length]:
                original_offsets += length
        for entry in git.text(repo, "verify-pack", "-v", str(pack.with_suffix(".idx"))).splitlines():
            fields = entry.split()
            if fields and fields[0] in (original | helpers):
                assert len(fields) in (5, 7), fields
                entries[fields[0]] = dict(offset=int(fields[4]), base_oid=fields[6] if len(fields) == 7 else None)
    return dict(
        packs=[dict(bytes=pack.stat().st_size, sha256=base["sha"](pack),
                    cruft_timestamp_index=pack.with_suffix(".mtimes").exists()) for pack in packs],
        present_objects=sorted(present), reachable_objects=sorted(reachable),
        present_helper_oids=sorted(helpers & present),
        helper_content_verified=sorted(helper_content), fsck_default=fsck.splitlines(),
        fsck_full_strict=strict.splitlines(),
        targets={item["oid"]: entries.get(item["oid"]) for item in fixture["assets"].values()},
        original_pack_present=original_pack.is_file() and base["sha"](original_pack) == manifest["delta_sha256"],
        payload_bytes_at_original_aligned_offsets=original_offsets,
        logical_payload_pages_aligned_in_any_pack=len(aligned),
        all_reachable_targets_readable_and_exact=True,
    )


def check_edit(base, git, repo, linked, fixture):
    for checkout in (repo, linked):
        assert git.text(checkout, "status", "--porcelain=v1") == ""
        for name, item in fixture["assets"].items():
            assert base["sha"](checkout / name) == item["sha256"]
    target = linked / "a.bin"
    with target.open("r+b") as stream:
        start = stream.read(1)
        stream.seek(0)
        stream.write(bytes([start[0] ^ 1]))
    assert git.text(linked, "status", "--porcelain=v1") == "M a.bin"
    assert git.text(repo, "status", "--porcelain=v1") == ""
    assert base["sha"](repo / "a.bin") == fixture["assets"]["a.bin"]["sha256"]
    git.run(linked, "restore", "--", "a.bin")
    assert git.text(linked, "status", "--porcelain=v1") == ""
    assert base["sha"](target) == fixture["assets"]["a.bin"]["sha256"]


def verify(args, base):
    artifacts = args.artifacts.resolve()
    manifest = json.loads((artifacts / "manifest.json").read_text())
    delta = artifacts / "delta.pack"
    assert base["sha"](delta) == manifest["delta_sha256"]
    assert os.uname().sysname == "Darwin" and os.uname().machine == "arm64"
    device = subprocess.check_output(["/bin/df", "-P", args.scratch], text=True).splitlines()[-1].split()[0]
    assert "APFS" in subprocess.check_output(["/usr/sbin/diskutil", "info", device], text=True)
    result = dict(status="RUNNING", git=subprocess.check_output([args.git, "--version"], text=True).strip(),
                  machine=subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.model"], text=True).strip(),
                  macos=subprocess.check_output(["/usr/bin/sw_vers", "-productVersion"], text=True).strip(),
                  filesystem="APFS", manifest=manifest, pack_age_seconds_before_maintenance=3600, trials=[])

    def save():
        temp = args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(result, indent=2) + "\n")
        temp.replace(args.output)

    save()
    for label, command in ARMS.items():
        with tempfile.TemporaryDirectory(dir=args.scratch, prefix=f"delta-{label}-") as folder:
            root = Path(folder)
            git = base["Git"](args.git, root)
            src, fixture = make_fixture(base, git, root)
            assert fixture == manifest["fixture"]
            native = root / "native.pack"
            base["write_pack"](git, src, native, fixture["native_oids"])
            repo = root / "target"
            repo.mkdir()
            git.run(repo, "init", "-qb", "main", "--object-format=sha1")
            original = base["install"](git, repo, delta)
            normal = base["install"](git, repo, native)
            first, second = fixture["commits"]
            git.run(repo, "update-ref", "refs/heads/main", second)
            git.run(repo, "reset", "--hard", second)
            linked = root / "linked"
            git.run(repo, "worktree", "add", "-q", "--detach", linked, first)
            check_edit(base, git, repo, linked, fixture)
            assert not list((repo / ".git/objects").glob("??/*"))
            source_assets = {name: (src / name).read_bytes() for name in fixture["assets"]}
            # Fresh enough for default GC's grace period and older than immediate expiry.
            old = time.time() - 3600
            for pack in (original, normal):
                os.utime(pack, (old, old))
                os.utime(pack.with_suffix(".idx"), (old, old))
            before = snapshot(base, git, repo, fixture, manifest, original, source_assets)
            assert before["original_pack_present"]
            assert before["payload_bytes_at_original_aligned_offsets"] == sum(len(data) for data in source_assets.values())
            assert all(before["targets"][row["oid"]]["base_oid"] == row["base_oid"] for row in fixture["assets"].values())
            start = time.perf_counter_ns()
            output = git.text(repo, *command)
            elapsed = (time.perf_counter_ns() - start) / 1e6
            after = snapshot(base, git, repo, fixture, manifest, original, source_assets)
            check_edit(base, git, repo, linked, fixture)
            git.run(repo, "worktree", "remove", linked)
            result["trials"].append(dict(arm=label, command=["git", *command], stdout=output,
                                         wall_ms=elapsed, before=before, after=after,
                                         tracked_edit_detected_and_isolated_before_after=True))
            save()
            print(label, len(after["present_helper_oids"]), after["logical_payload_pages_aligned_in_any_pack"], flush=True)
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--helper", type=Path, default=Path(__file__).resolve().parents[1] / "run.py")
    sub = parser.add_subparsers(required=True)
    setup = sub.add_parser("prepare")
    setup.add_argument("--producer", type=Path, required=True)
    setup.add_argument("--output", type=Path, required=True)
    setup.add_argument("--git", default="/usr/bin/git")
    setup.set_defaults(main=prepare)
    test = sub.add_parser("verify")
    for key in ("artifacts", "scratch", "output"):
        test.add_argument("--" + key, type=Path, required=True)
    test.add_argument("--git", default="/opt/homebrew/bin/git")
    test.set_defaults(main=verify)
    args = parser.parse_args()
    args.main(args, helpers(args.helper))
