"""Exercise the private Rust stage on one disposable APFS image."""

import hashlib
import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile

from t3_compression import TrialImage as Image, native_env, prepare

fixture = Path(sys.argv[1]).resolve(strict=True)
binary = Path(sys.argv[2]).resolve(strict=True)
encoding = ["parallel"]
git = "/opt/homebrew/bin/git"
tree = "dc2bc7102cf41b0ebacbc8b0534d7baac7060d09"
with tempfile.TemporaryDirectory(dir=".") as work:
    work = Path(work).resolve()
    source = work / "source"
    prepare(source, fixture)
    image = Image(work)
    try:
        image.attach()
        root = image.mount.resolve()
        repo = root / "fixture"
        subprocess.run([git, "clone", "--no-local", "-q", source, repo], check=True, env=native_env(work))
        cache = root / "profile/caches/worktree-checkouts"
        stage = cache / "bucket/.staging-smoke"
        files = stage / "files"
        files.mkdir(parents=True)
        env = native_env(work) | {"GIT_INDEX_FILE": str(stage / "index")}
        data = subprocess.check_output(
            [binary, cache, files, tree, *encoding, f"--git-dir={repo / '.git'}", f"--work-tree={files}"],
            text=True, env=env,
        )
        result = json.loads(data)
        assert result["reused_paths"] == 319 and result["native_paths"] == 1298
        assert result["inline_paths"] == 79 and result["resource_paths"] == 240
        assert (files / "link").lstat().st_mode == (repo / "link").lstat().st_mode
        assert (files / "link").readlink() == (repo / "link").readlink()
        entries = sorted(repo.rglob("*.ts"))
        block_savings = []
        sector = 512
        block = os.statvfs(root).f_frsize
        assert block == 4096
        for original in entries:
            staged = files / original.relative_to(repo)
            assert hashlib.sha256(staged.read_bytes()).digest() == hashlib.sha256(original.read_bytes()).digest()
            if staged.stat().st_flags & 32:
                difference = original.stat().st_blocks - staged.stat().st_blocks
                assert (difference * sector) % block == 0
                block_savings.append(difference * sector // block)
        assert len(block_savings) == 319
        result["observed_st_blocks_readback"] = dict(
            paths=len(block_savings), min_blocks=min(block_savings),
            total_blocks=sum(block_savings), at_least_three=sum(x >= 3 for x in block_savings))
        result["verified_ts_files"] = len(entries)
        # Damage only the native-fallback control in this disposable repo.
        # A selected-entry-only verification would miss this corruption.
        control = subprocess.check_output([git, "-C", repo, "rev-parse", "HEAD:random.bin"], text=True).strip()
        index, = (repo / ".git/objects/pack").glob("*.idx")
        details = subprocess.check_output([git, "verify-pack", "-v", index], text=True)
        object_row = next(line.split() for line in details.splitlines() if line.startswith(control + " "))
        assert object_row[1] == "blob" and int(object_row[3]) > 100
        pack = index.with_suffix(".pack")
        pack.chmod(stat.S_IMODE(pack.stat().st_mode) | stat.S_IWUSR)
        with pack.open("r+b") as handle:
            offset = int(object_row[4]) + 16
            handle.seek(offset)
            byte = handle.read(1)
            handle.seek(offset)
            handle.write(bytes([byte[0] ^ 1]))
        bad = cache / "bucket/.staging-corrupt"
        rejected = bad / "files"
        rejected.mkdir(parents=True)
        corrupted = subprocess.run(
            [binary, cache, rejected, tree, *encoding, f"--git-dir={repo / '.git'}", f"--work-tree={rejected}"],
            env=native_env(work) | {"GIT_INDEX_FILE": str(bad / "index")},
            text=True, capture_output=True,
        )
        assert corrupted.returncode and "Git pack or index checksum mismatch" in corrupted.stderr
        assert not any(rejected.iterdir()) and not (bad / "index").exists()
        result["rejected_corrupted_native_fallback_record"] = True
        print(json.dumps(result, indent=2))
    finally:
        image.detach()
