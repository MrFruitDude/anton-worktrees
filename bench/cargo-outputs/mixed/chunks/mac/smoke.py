"""Deterministic smoke test for the frozen Rust chunk study."""
import hashlib
import json
from pathlib import Path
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
    files = [{"original": original, "duplicate": original, "shifted": shifted,
              "random": shuffled, "empty": b""},
             {"duplicate": original, "shifted": shifted, "random": shuffled, "empty": b""}]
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
        pack = json.loads(run(root, binary, "pack", inventory, archive, mode, "4096"))
        archive_hash = sha(archive)
        checked = json.loads(run(root, binary, "verify", archive, inventory))
        assert pack["files"] == checked["files_verified"] == len(paths)
        assert checked["reads_verified"] == 1024 and pack["bytes"] == archive.stat().st_size
        assert pack["logical"] == sum(sum(len(x) for x in group.values()) for group in files)
        refused = failure(root, binary, "pack", inventory, archive, mode, "4096",
                          expected="destination exists")
        assert sha(archive) == archive_hash
        assert witness() == before
        measured.append({"mode": mode, "archive_sha256": archive_hash, "pack": pack,
                         "verify": checked, "noclobber": refused})
    wrong = json.loads(inventory.read_text())
    wrong["groups"][0]["files"]["generated/original.bin"]["sha256"] = "0" * 64
    bad_inventory = root / "wrong.json"
    bad_inventory.write_text(json.dumps(wrong))
    forbidden = root / "mismatch-must-not-exist"
    wrong_pack = failure(root, binary, "pack", bad_inventory, forbidden, "gear", "4096",
                         expected="inventory entry changed")
    assert not forbidden.exists()
    wrong_verify = failure(root, binary, "verify", root / "gear.archive", bad_inventory,
                           expected="wrong archive entry")
    damage = bytearray((root / "fixed.archive").read_bytes())
    damage[0] ^= 0xff
    corrupt = root / "corrupt.archive"
    corrupt.write_bytes(damage)
    corrupt_verify = failure(root, binary, "verify", corrupt, inventory)
    assert witness() == before
    assert [run(tree, "git", "status", "--porcelain", "--untracked-files=all") for tree in trees] == ["", ""]
    result = {"state": "complete", "modes": measured, "source_evidence_before_and_after": before,
              "source_preserved": True, "clean_git_status": True, "wrong_inventory_pack_refused": wrong_pack,
              "wrong_inventory_archive_rejected": wrong_verify, "corrupt_payload_rejected": corrupt_verify}
    (root / "results.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
