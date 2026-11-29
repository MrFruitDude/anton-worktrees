"""Run the packaged Cargo worker as a transient systemd user unit."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("binary", "manifest", "samples", "scratch", "output"):
        p.add_argument("--" + key, type=lambda s: Path(s).resolve(), required=True)
    a = p.parse_args()
    assert not a.output.exists()
    row = next(
        x
        for x in json.loads(a.manifest.read_text())["samples"]
        if x["profile"] == "debug" and x["name"].endswith(".rlib")
    )
    with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
        base = Path(tmp)
        home = base / "home"
        home.mkdir()
        repo, linked = base / "repo", base / "peer"
        sandbox = {
            "HOME": str(home),
            "STRATA_HOME": str(base / "state"),
            "PATH": os.defpath,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "LC_ALL": "C",
        }

        def cli(*args):
            return subprocess.check_output(args, env=sandbox, text=True).strip()

        cli("git", "init", "-q", "-b", "main", repo)
        (repo / ".gitignore").write_text("/target/\n")
        cli("git", "-C", repo, "add", ".")
        cli(
            "git",
            "-C",
            repo,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=x@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        cli("git", "-C", repo, "worktree", "add", "-q", "--detach", linked)
        rel = Path(row["relative"])
        assert not rel.is_absolute() and ".." not in rel.parts
        paths = [r / rel for r in (repo, linked)]

        def sha(path):
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()

        for path in paths:
            path.parent.mkdir(parents=True)
            with (
                path.open("xb") as target,
                (a.samples / row["profile"] / row["name"]).open("rb") as src,
            ):
                shutil.copyfileobj(src, target)
        inodes = [p.stat().st_ino for p in paths]
        assert len(set(inodes)) == 2
        cli(a.binary, "register", repo)
        runtime = f"/run/user/{os.getuid()}"
        session = dict(
            os.environ,
            XDG_RUNTIME_DIR=runtime,
            DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus",
        )
        reports = []
        for _ in range(12):
            out = subprocess.check_output(
                [
                    "systemd-run",
                    "--user",
                    "--wait",
                    "--quiet",
                    "--pipe",
                    "--collect",
                    "--property=Nice=15",
                    "--property=IOSchedulingClass=idle",
                    *(f"--setenv={k}={v}" for k, v in sandbox.items()),
                    "--setenv=STRATA_CARGO_OUTPUTS=1",
                    a.binary,
                    "maintain",
                ],
                env=session,
                text=True,
            )
            r = json.loads(out)
            reports.append({"status": r["status"], "cargo_outputs": r["cargo_outputs"]})
            if r["status"] == "idle":
                break
        else:
            raise AssertionError("worker did not finish")
        accepted = sum(
            v["bytes_accepted"] for r in reports for v in r["cargo_outputs"].values()
        )
        assert accepted == row["size"] and all(sha(p) == row["sha256"] for p in paths)
        assert [p.stat().st_ino for p in paths] == inodes
        with paths[1].open("r+b") as stream:
            val = stream.read(1)
            stream.seek(0)
            stream.write(bytes([val[0] ^ 1]))
        assert sha(paths[0]) == row["sha256"] and sha(paths[1]) != row["sha256"]
        assert all(
            not cli("git", "-C", root, "status", "--porcelain")
            for root in (repo, linked)
        )
        a.output.write_text(
            json.dumps(
                {
                    "status": "COMPLETE",
                    "scheduler": "systemd user transient",
                    "worker_sha256": sha(a.binary),
                    "artifact": row,
                    "accepted": accepted,
                    "passes": reports,
                    "edit_isolation": True,
                    "verified_clean": True,
                },
                indent=2,
            )
            + "\n"
        )


if __name__ == "__main__":
    main()
