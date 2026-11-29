"""Deterministic smoke test for the frozen Rust chunk study."""
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(cwd, *cmd):
    return subprocess.check_output(cmd, cwd=cwd, text=True).strip()


def failure(cwd, *cmd, expected=None):
    row = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=30)
    assert row.returncode != 0, row.stdout
    if expected is not None:
        assert expected in row.stderr, row.stderr
    return {"exit": row.returncode, "stderr": row.stderr.strip()}


def main():
    root = Path.cwd()
    binary = Path(sys.argv[1]).resolve(strict=True)
    source = root / "fixture"
    subprocess.run(["git", "init", "-q", "-b", "main", source], check=True)
    (source / ".gitignore").write_text("/generated/\n")
    run(source, "git", "add", ".gitignore")
    run(source, "git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "local archive fixture")
    trees = [root / "tree-a", root / "tree-b"]
    for tree in trees:
        run(source, "git", "worktree", "add", "-q", "--detach", tree, "HEAD")
        (tree / "generated").mkdir()
    original = b"small archive worktree check\n" * 313 + hashlib.shake_256(b"original-v1").digest(114_000)
    shuffled = hashlib.shake_256(b"random-v1").digest(97_755)
    shifted = b"odd shift + header\n" + original
    edited = bytearray(original)
    for i in range(10391, len(edited), 6607):
        edited[i] ^= 0x42
    files = [{"original": original, "duplicate": original, "shifted": shifted,
              "random": shuffled, "empty": b"", "edited": edited},
             {"duplicate": original, "shifted": shifted, "random": shuffled, "empty": b"",
              "edited": edited}]
    groups, paths = [], []
    for tree, group in zip(trees, files):
        listed = {}
        for label, data in group.items():
            relative = f"generated/{label}.bin"
            path = tree / relative
            path.write_bytes(data)
            paths.append(path)
            listed[relative] = {"bytes": len(data), "sha256": sha(path)}
        groups.append({"root": str(tree), "files": listed})

    def witness():
        evidence = {}
        for path in paths:
            stat = path.stat()
            evidence[str(path.relative_to(root))] = {
                "sha256": sha(path), "bytes": stat.st_size, "inode": stat.st_ino,
                "mtime_ns": stat.st_mtime_ns, "mode": stat.st_mode,
            }
        return evidence

    inventory = root / "inventory.json"
    inventory.write_text(json.dumps({"groups": groups}))
    before = witness()
    measured = []
    for mode in ("whole", "fixed", "gear"):
        archive = root / f"{mode}.archive"
        pack = json.loads(run(root, binary, "pack", inventory, archive, mode, "4096", "12", "4096", "true"))
        archive_hash = sha(archive)
        checked = json.loads(run(root, binary, "verify", archive, inventory))
        assert pack["files"] == checked["files_verified"] == len(paths)
        assert checked["reads_verified"] == 1024 and pack["bytes"] == archive.stat().st_size
        assert pack["reused_file_recipes"] >= 5
        assert (checked["packed_advised_cold_read"] is None) == (sys.platform == "darwin")
        direct = []
        for offset, size in ((4089, 123), (7361, 35203), (len(original) - 23, 23)):
            decoded = subprocess.check_output([binary, "read", archive, "tree-00/generated/original.bin",
                                               str(offset), str(size)], cwd=root)
            assert decoded == original[offset:offset + size]
            direct.append({"offset": offset, "size": size, "sha256": hashlib.sha256(decoded).hexdigest()})
        nothing = subprocess.check_output([binary, "read", archive, "tree-01/generated/empty.bin", "0", "0"], cwd=root)
        assert not nothing
        assert pack["logical"] == sum(sum(len(x) for x in group.values()) for group in files)
        refused = failure(root, binary, "pack", inventory, archive, mode, "4096", "12", "4096", "true",
                          expected="destination exists")
        assert sha(archive) == archive_hash
        assert witness() == before
        measured.append({"mode": mode, "archive_sha256": archive_hash, "pack": pack,
                         "verify": checked, "noclobber": refused, "direct_reads": direct})
    wrong = json.loads(inventory.read_text())
    wrong["groups"][0]["files"]["generated/original.bin"]["sha256"] = "0" * 64
    bad_inventory = root / "wrong.json"
    bad_inventory.write_text(json.dumps(wrong))
    forbidden = root / "mismatch-must-not-exist"
    wrong_pack = failure(root, binary, "pack", bad_inventory, forbidden, "gear", "4096", "12", "4096", "true",
                         expected="inventory entry changed")
    assert not forbidden.exists()
    wrong_verify = failure(root, binary, "verify", root / "gear.archive", bad_inventory,
                           expected="wrong archive entry")
    damage = bytearray((root / "fixed.archive").read_bytes())
    damage[0] ^= 0xff
    corrupt = root / "corrupt.archive"
    corrupt.write_bytes(damage)
    corrupt_verify = failure(root, binary, "verify", corrupt, inventory)
    controls = {}
    def rejected_pack(label, manifest_text, expected):
        manifest = root / (label + ".json")
        manifest.write_text(manifest_text)
        output = root / (label + ".must-not-exist")
        controls[label] = failure(root, binary, "pack", manifest, output, "gear", "4096", "12",
                                  "4096", "true", expected=expected)
        assert not output.exists()

    rejected_pack("zero_files", '{"groups":[{"root":".","files":{}}]}', "inventory has zero files")
    missing = json.loads(inventory.read_text())
    missing["groups"][0]["files"]["generated/nonexistent.bin"] = {
        "bytes": 8, "sha256": hashlib.sha256(b"missing!").hexdigest()
    }
    rejected_pack("missing_input", json.dumps(missing), "No such file or directory")
    oversized = json.loads(inventory.read_text())
    oversized["groups"][0]["files"]["generated/original.bin"]["bytes"] = (256 << 20) + 1
    rejected_pack("oversized_file", json.dumps(oversized), "source exceeds per-file size limit")
    too_many = {"groups": [{"root": ".", "files": {
        str(i): {"bytes": 0, "sha256": "0" * 64} for i in range(4097)
    }}]}
    rejected_pack("too_many_files", json.dumps(too_many), "too many inventory files")
    oversized_manifest = root / "oversized-manifest.json"
    with oversized_manifest.open("wb") as file:
        file.truncate((16 << 20) + 1)
    controls["oversized_manifest"] = failure(root, binary, "pack", oversized_manifest, forbidden,
                                               "gear", "4096", "12", "4096", "true",
                                               expected="inventory exceeds size limit")
    assert not forbidden.exists()
    too_large = root / "oversized-index.arc"
    with too_large.open("wb") as file:
        file.seek((32 << 20) + 1)
        file.write(struct.pack("<QQ8s", 0, 0, b"ANTLAB03"))
    controls["oversized_index"] = failure(root, binary, "verify", too_large, inventory,
                                           expected="invalid index length")
    controls["invalid_range"] = failure(root, binary, "read", root / "fixed.archive",
                                         "tree-00/generated/original.bin", str(len(original)), "1",
                                         expected="invalid read range")
    controls["unknown_entry"] = failure(root, binary, "read", root / "gear.archive", "absent", "0", "1",
                                         expected="unknown archive path")
    archive = (root / "gear.archive").read_bytes()
    offset, dictionary, magic = struct.unpack("<QQ8s", archive[-24:])
    index = json.loads(archive[offset:-24])
    referenced = next(chunk for chunk in index["chunks"] if "b" in chunk)
    referenced["b"] = len(index["chunks"]) + 1
    invalid_reference = root / "bad-reference.archive"
    invalid_reference.write_bytes(archive[:offset] + json.dumps(index).encode() +
                                  struct.pack("<QQ8s", offset, dictionary, magic))
    controls["forward_donor"] = failure(root, binary, "verify", invalid_reference, inventory)
    assert witness() == before
    assert [run(tree, "git", "status", "--porcelain", "--untracked-files=all") for tree in trees] == ["", ""]
    result = {"state": "complete", "modes": measured, "source_evidence_before_and_after": before,
              "source_preserved": True, "clean_git_status": True, "wrong_inventory_pack_refused": wrong_pack,
              "wrong_inventory_archive_rejected": wrong_verify, "corrupt_payload_rejected": corrupt_verify,
              "controls": controls}
    (root / "results.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
