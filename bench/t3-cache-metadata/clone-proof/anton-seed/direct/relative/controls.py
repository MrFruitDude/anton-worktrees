"""Exercise checkout metadata, symlink isolation and Git edit detection on APFS."""

import argparse
import ctypes
import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from materialize import GIT


def birth_ns(path):
    request = struct.pack("=HH5I", 5, 0, 0x200, 0, 0, 0, 0)
    result = ctypes.create_string_buffer(20)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.getattrlist(os.fsencode(path), request, result, len(result), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(path))
    length, seconds, nanos = struct.unpack("=Iqq", result.raw)
    assert length == 20
    return seconds * 10**9 + nanos


def snapshot(path):
    st = path.lstat()
    return {
        "inode": st.st_ino,
        "mode": stat.S_IMODE(st.st_mode),
        "flags": st.st_flags,
        "birth": birth_ns(path),
        "access": st.st_atime_ns,
        "change": st.st_ctime_ns,
        "modify": st.st_mtime_ns,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anton", type=lambda v: Path(v).resolve(), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(
        dir="/private/tmp", prefix="ant-fdcontrol-"
    ) as tmp:
        base = Path(tmp)
        repo = base / "repo"
        repo.mkdir()
        outside = base / "outside"
        outside.write_bytes(b"outside")
        watched = "ordinary"
        names = [
            watched,
            "dir/executable",
            "dir/external-link",
            "dir/broken-link",
            "dir/sp ace-λ\n",
        ]
        (repo / "dir").mkdir()
        (repo / watched).write_bytes(b"initial")
        (repo / names[1]).write_bytes(b"executable")
        (repo / names[1]).chmod(0o755)
        (repo / names[2]).symlink_to(outside)
        (repo / names[3]).symlink_to("../absent")
        (repo / names[4]).write_bytes(b"raw path")
        bindir = base / "bin"
        bindir.mkdir()
        shim = bindir / "git"
        shim.symlink_to(args.anton)
        env = {
            "LC_ALL": "C",
            "PATH": str(bindir) + ":/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(base),
            "STRATA_HOME": str(base / "state"),
            "STRATA_TRACE": str(base / "hits"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        def run(*cmd):
            return subprocess.run(
                cmd, cwd=base, env=env, check=True, capture_output=True
            ).stdout

        run(GIT, "-C", repo, "init", "-qb", "main")
        run(GIT, "-C", repo, "add", ".")
        run(
            GIT,
            "-C",
            repo,
            "-c",
            "user.name=Anton",
            "-c",
            "user.email=bench@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        run(args.anton, "register", repo)
        run(shim, "-C", repo, "worktree", "add", "--detach", base / "first", "HEAD")
        run(args.anton, "warm")
        (index,) = (base / "state" / "seeds").rglob("index.sha256")
        seed = index.parent / "tree"
        old_seed = {n: snapshot(seed / n) for n in names}
        target_before = snapshot(outside)
        time.sleep(1.05)
        rows = []
        try:
            for option in (None, "core.trustctime=false", "core.checkStat=minimal"):
                for arm in ("git", "relative"):
                    target = base / "worktree"
                    before = time.time_ns()
                    hits = (
                        (base / "hits").read_bytes()
                        if (base / "hits").exists()
                        else b""
                    )
                    run(
                        GIT if arm == "git" else shim,
                        "-C",
                        repo,
                        "worktree",
                        "add",
                        "--detach",
                        target,
                        "HEAD",
                    )
                    after = time.time_ns()
                    new_hits = (
                        (base / "hits").read_bytes()
                        if (base / "hits").exists()
                        else b""
                    )
                    assert new_hits[len(hits) :].splitlines() == (
                        [] if arm == "git" else [b"seed-hit"]
                    )
                    for name in ("", "dir", *names):
                        path = target / name
                        actual = snapshot(path)
                        for field in ("birth", "access", "modify"):
                            assert before <= actual[field] <= after, (
                                arm,
                                name,
                                field,
                                actual[field],
                                before,
                                after,
                            )
                        assert actual["flags"] & 2 == 0
                        assert actual["mode"] == snapshot(repo / name)["mode"], (
                            arm,
                            name,
                        )
                    assert os.readlink(target / names[2]) == str(outside)
                    assert os.readlink(target / names[3]) == "../absent"
                    assert not (target / "absent").exists()
                    assert (target / names[4]).read_bytes() == b"raw path"
                    st = (target / watched).stat()
                    (target / watched).write_bytes(b"changed")
                    os.utime(target / watched, ns=(st.st_atime_ns, st.st_mtime_ns))
                    probe = [GIT, "-C", target]
                    if option:
                        probe += ["-c", option]
                    dirty = run(*probe, "status", "--porcelain", "--", watched)
                    rows.append(
                        {
                            "arm": arm,
                            "setting": option or "default",
                            "status": dirty.decode().strip("\n"),
                            "fresh_entries": len(names) + 2,
                        }
                    )
                    assert snapshot(outside) == target_before
                    run(GIT, "-C", repo, "worktree", "remove", "--force", target)
            assert all(
                row["status"] == " M ordinary"
                for row in rows
                if row["arm"] == "relative"
            )
            for n, old in old_seed.items():
                # A filesystem may update atime when cloning or inspecting a seed.
                fresh = snapshot(seed / n)
                assert all(fresh[k] == old[k] for k in old if k != "access")
            assert (
                (seed / watched).read_bytes()
                == (repo / watched).read_bytes()
                == b"initial"
            )
        finally:
            run(args.anton, "clear-seeds")
    args.output.write_text(
        json.dumps(
            {
                "status": "COMPLETE",
                "binary_sha256": hashlib.sha256(args.anton.read_bytes()).hexdigest(),
                "rows": rows,
                "external_target_unchanged": True,
                "seed_verified": True,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
