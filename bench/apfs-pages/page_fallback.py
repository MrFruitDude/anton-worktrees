"""Negative controls for changed-file reservation on a private default APFS mount."""

import json
import os
import sys
import tempfile
from pathlib import Path
from bench import GIT, Image, compare, git, manifest, require, run
from pages import clean_env


def main(binary, output):
    require(not output.exists(), "output exists")
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="page-guards-") as td:
        base = Path(td).resolve()
        home = base / "home"
        home.mkdir()
        env = dict(clean_env(home), QUALIFY_NATIVE_TIMES="1", QUALIFY_PAGES="1")
        image = Image(base)
        run(
            "hdiutil",
            "attach",
            "-quiet",
            "-owners",
            "on",
            "-nobrowse",
            "-mountpoint",
            image.mount,
            image.path,
        )
        image.attached = True
        try:
            root = image.mount
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main", env=env)
            size = 2 << 20
            for name in ["dense", "grew", "shrunk", "moded", "local-edit"]:
                (repo / name).write_bytes(b"a" * size)

            def commit():
                git(repo, "add", "-A", env=env)
                git(repo, "commit", "-qm", "guard fixture", env=env)
                return git(repo, "rev-parse", "HEAD", env=env).decode().strip()

            old = commit()
            cache = root / "cache"
            run(binary, "exact", GIT, repo, cache, old, env=env)
            [donor] = cache.glob("rust-v1/*/*/tree")
            (repo / "dense").write_bytes(b"b" * size)
            (repo / "grew").write_bytes(b"a" * size + b"tail")
            (repo / "shrunk").write_bytes(b"a" * (size - 1))
            (repo / "moded").chmod(0o755)
            with (repo / "local-edit").open("r+b") as f:
                f.seek(4096)
                f.write(b"changed")
            new = commit()
            entries = [donor.parent, *donor.parent.rglob("*")]

            def snapshot():
                return [
                    (
                        s.st_atime_ns,
                        s.st_mtime_ns,
                        s.st_ctime_ns,
                        s.st_birthtime,
                        s.st_flags,
                        s.st_ino,
                        s.st_size,
                    )
                    for s in (p.lstat() for p in entries)
                ]

            before = snapshot()
            log = (
                run(binary, "adjacent", GIT, repo, cache, new, env=env).decode().strip()
            )
            require(
                log == "page_files=1 git_oracle_bytes=2097152 page_bytes=4096 runs=1",
                log,
            )
            require(snapshot() == before, "donor stat mutation")
            native, managed = root / "native", root / "managed"
            git(repo, "worktree", "add", "--detach", native, new, env=env)
            run(binary, "add", GIT, repo, cache, new, managed, env=env)
            compare(manifest(native), manifest(managed), "fallback output")
            require(
                not git(managed, "status", "--porcelain=v1", "-z", env=env),
                "fallback dirty",
            )
            require(
                all(not p.is_file() for p in cache.rglob("page-file-*")),
                "unpublished data residue",
            )
            output.write_text(
                json.dumps(
                    dict(
                        git_oracle_retained=[
                            "dense rewrite",
                            "growth",
                            "shrinkage",
                            "mode change",
                        ],
                        patched=log,
                        full_manifest_and_clean_status="matched native",
                        default_mount_prior_seed_stat="unchanged",
                    ),
                    indent=2,
                )
                + "\n"
            )
        finally:
            image.detach()


if __name__ == "__main__":
    os.umask(0o022)
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]))
