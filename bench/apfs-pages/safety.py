"""Private default-mount APFS probes outside all performance timings."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from bench import GIT, Image, compare, git, manifest, require, run


def main(binary, outfile):
    binary = binary.resolve()
    require(not outfile.exists(), "output exists")
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="safety-") as d:
        base = Path(d).resolve()
        home = base / "home"
        home.mkdir()
        env = dict(
            PATH="/usr/bin:/bin:/usr/sbin:/sbin",
            HOME=str(home),
            LC_ALL="C",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
            QUALIFY_NATIVE_TIMES="1",
            GIT_AUTHOR_EMAIL="bench@example.invalid",
            GIT_AUTHOR_NAME="Bench",
            GIT_COMMITTER_EMAIL="bench@example.invalid",
            GIT_COMMITTER_NAME="Bench",
        )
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
            repo, cache = root / "repo", root / "cache"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main", env=env)
            canary = root / "outside"
            canary.mkdir()
            (canary / "marker").write_text("must survive\n")
            (repo / "link").symlink_to(canary)
            (repo / "unchanged").mkdir()
            (repo / "unchanged" / "regular").write_text("unchanged")
            (repo / "keep-link").symlink_to("unchanged/regular")

            def commit():
                git(repo, "add", "-A", env=env)
                git(repo, "commit", "-qm", "fixture", env=env)
                return git(repo, "rev-parse", "HEAD", env=env).decode().strip()

            rev0 = commit()
            run(binary, "exact", GIT, repo, cache, rev0, env=env)
            [tree0] = cache.glob("rust-v1/*/*/tree")
            donor = tree0.parent
            paths = [donor, *sorted(donor.rglob("*"))]

            def stats():
                return {str(p.relative_to(donor)): p.lstat() for p in paths}

            before = stats()
            (repo / "link").unlink()
            (repo / "link").mkdir()
            (repo / "link" / "marker").write_text("inner marker\n")
            rev1 = commit()
            time.sleep(1.05)
            start = time.time_ns()
            run(binary, "adjacent", GIT, repo, cache, rev1, env=env)
            finish = time.time_ns()
            after = stats()
            atime = [p for p in before if before[p].st_atime_ns != after[p].st_atime_ns]
            fields = "st_dev st_ino st_size st_flags st_mode st_uid st_gid st_nlink st_birthtime st_mtime_ns st_ctime_ns".split()
            require(
                all(
                    getattr(before[p], k) == getattr(after[p], k)
                    for k in fields
                    for p in before
                ),
                "donor metadata mutation",
            )
            require(
                (canary / "marker").read_bytes() == b"must survive\n",
                "symlink escaped staging",
            )
            [tree1] = set(cache.glob("rust-v1/*/*/tree")) - {tree0}

            def ages(tree, lo, hi):
                paths = {
                    "unchanged_file": "unchanged/regular",
                    "unchanged_dir": "unchanged",
                    "unchanged_link": "keep-link",
                    "changed_file": "link/marker",
                }
                result = {}
                for name, path in paths.items():
                    s = (tree / path).lstat()
                    result[name] = dict(
                        mtime_fresh=lo <= s.st_mtime_ns <= hi,
                        ctime_fresh=lo <= s.st_ctime_ns <= hi,
                        birthtime_fresh=lo <= round(s.st_birthtime * 1e9) <= hi,
                    )
                return result

            result = dict(
                mount="default atime, owners enabled",
                donor_atime_changes=atime,
                donor_other_stat_fields_unchanged=fields,
                external_symlink_canary="intact",
                derived_seed_times=ages(tree1, start, finish),
            )
            for name in ["native", "managed"]:
                t = root / name
                start = time.time_ns()
                if name == "native":
                    git(repo, "worktree", "add", "--detach", t, rev1, env=env)
                else:
                    run(binary, "add", GIT, repo, cache, rev1, t, env=env)
                result[name + "_times"] = ages(t, start, time.time_ns())
            compare(
                manifest(root / "native"),
                manifest(root / "managed"),
                "external symlink transition parity",
            )
            require(not atime, "donor atime changed")
            for key in ["derived_seed_times", "native_times", "managed_times"]:
                require(
                    all(all(record.values()) for record in result[key].values()),
                    f"stale timestamps in {key}: {result[key]}",
                )
            # A changed .gitattributes can convert an unchanged blob. Require refusal
            # then prove an explicit full warm produces native LF bytes while the old seed retains CRLF.
            (repo / ".gitattributes").write_text("unchanged/regular text eol=crlf\n")
            (repo / "unchanged/regular").write_bytes(b"first\nsecond\n")
            rev2 = commit()
            run(binary, "exact", GIT, repo, cache, rev2, env=env)
            (repo / ".gitattributes").write_text("unchanged/regular text eol=lf\n")
            rev3 = commit()

            def reject(oid, reason):
                p = subprocess.run(
                    [binary, "adjacent", GIT, repo, cache, oid],
                    env=env,
                    capture_output=True,
                )
                require(
                    p.returncode != 0 and reason in p.stderr,
                    f"unexpected refusal: {p.stderr!r}",
                )
                require(
                    not list(cache.rglob(".strata-worktree-*")),
                    "private staging residue",
                )

            reject(rev3, b"unsupported pathname or attributes")
            run(binary, "exact", GIT, repo, cache, rev3, env=env)
            last = root / "fallback"
            run(binary, "add", GIT, repo, cache, rev3, last, env=env)
            require(
                (last / "unchanged/regular").read_bytes() == b"first\nsecond\n",
                "attribute fallback conversion",
            )
            previous = root / "crlf"
            run(binary, "add", GIT, repo, cache, rev2, previous, env=env)
            require(
                (previous / "unchanged/regular").read_bytes() == b"first\r\nsecond\r\n",
                "old conversion",
            )
            result["changed_attributes"] = (
                "refused before publication; explicit exact fallback produced LF; old seed still produced CRLF"
            )
            # Isolate case-only rename from the attributes guard.
            (repo / ".gitattributes").unlink()
            rev4 = commit()
            run(binary, "exact", GIT, repo, cache, rev4, env=env)
            git(repo, "mv", "keep-link", "temp-name", env=env)
            git(repo, "mv", "temp-name", "Keep-link", env=env)
            rev5 = commit()
            reject(rev5, b"case alias")
            result["case_only_rename"] = "refused; no staging residue"
            outfile.write_text(json.dumps(result, indent=2) + "\n")
        finally:
            image.detach()


if __name__ == "__main__":
    os.umask(0o022)
    main(*(Path(s) for s in sys.argv[1:]))
