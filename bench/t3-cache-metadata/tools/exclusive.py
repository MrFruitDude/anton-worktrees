"""Check the experimental publisher preserves occupied names and symlinks on macOS."""

import argparse, json
from pathlib import Path
import subprocess, tempfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--stage", type=Path, required=True)
p.add_argument("--scratch", type=Path, required=True)
p.add_argument("--output", type=Path, required=True)
a = p.parse_args()
cases = []
with tempfile.TemporaryDirectory(dir=a.scratch) as folder:
    for case in (
        "regular",
        "symlink",
        "directory",
        "git-pointer",
        "symlink-root",
        "success",
    ):
        root = Path(folder).resolve() / case
        root.mkdir()
        cached = root / "cache"
        cached.mkdir()
        (cached / "payload").write_bytes(b"private")
        if case == "git-pointer":
            (cached / ".git").write_bytes(b"from-staging")
        outside = root / "outside"
        outside.write_bytes(b"outside")
        prepared = root / "snapshot"
        subprocess.run([a.stage, "stage", cached, prepared], check=True)
        work = root / "work"
        work.mkdir()
        (work / ".git").write_bytes(b"gitdir: fixture")
        target = work / "payload"
        if case == "regular":
            target.write_bytes(b"keep")
        if case == "directory":
            target.mkdir()
        if case == "symlink":
            target.symlink_to(outside)
        dest = work
        if case == "symlink-root":
            dest = root / "alias"
            dest.symlink_to(work, target_is_directory=True)
        result = subprocess.run(
            [a.stage, "publish", prepared, dest], capture_output=True
        )
        assert (result.returncode == 0) == (case == "success")
        assert (
            outside.read_bytes() == b"outside"
            and (work / ".git").read_bytes() == b"gitdir: fixture"
        )
        if case == "regular":
            assert target.read_bytes() == b"keep"
        if case == "directory":
            assert target.is_dir()
        if case == "symlink":
            assert target.is_symlink()
        if case == "success":
            assert (
                target.read_bytes() == b"private"
                and not (prepared / "payload").exists()
            )
            target.write_bytes(b"user edit")
            assert (cached / "payload").read_bytes() == b"private"
        else:
            assert (prepared / "payload").read_bytes() == b"private"
        cases.append(dict(case=case, exit=result.returncode, preserved=True))
a.output.write_text(json.dumps(cases, indent=2) + "\n")
