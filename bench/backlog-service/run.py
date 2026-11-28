"""Measure bounded Linux maintenance activations on disposable Btrfs worktrees."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from worktree_io import extents, union_bytes


def trial(parent, binary, backlog, delay, systemd=False):
    with tempfile.TemporaryDirectory(prefix="backlog-", dir=parent) as tmp:
        root = Path(tmp)
        env = dict(PATH="/usr/bin:/bin", HOME=tmp, STRATA_HOME=str(root / "private"),
                   LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_OPTIONAL_LOCKS="0")
        def run(*cmd):
            return subprocess.run(cmd, env=env, cwd=root, check=True, capture_output=True,
                                  timeout=120).stdout

        def git(tree, *args):
            return run("git", "-C", tree, "-c", "user.name=Fixture",
                       "-c", "user.email=fixture@example.invalid", *args)

        # Suppress transparent compression on this private fixture so FIEMAP
        # lengths have an unambiguous physical meaning.
        run("chattr", "+m", root)
        main = root / "source"
        run("git", "init", "-q", "-b", "main", main)
        generator = random.Random(54)
        names = [f"file-{i:04d}" for i in range(640)]
        for name in names:
            (main / name).write_bytes(generator.randbytes(8192))
        git(main, "add", ".")
        git(main, "commit", "-qm", "fixture")
        trees = [main]
        for i in range(8):
            path = root / f"linked-{i}"
            git(main, "worktree", "add", "-q", "--detach", path, "HEAD")
            trees.append(path)
        # Include one uncommitted private edit with its original size and mtime.
        dirty = trees[-1] / names[0]
        old = dirty.stat()
        dirty.write_bytes(b"private!" + dirty.read_bytes()[8:])
        os.utime(dirty, ns=(old.st_atime_ns, old.st_mtime_ns))
        paths = [tree / name for tree in trees for name in names]

        def inspect():
            digest = hashlib.sha256()
            for path in paths:
                digest.update(path.read_bytes())
            return dict(sha256=digest.hexdigest(),
                        statuses=[git(t, "status", "--porcelain=v1").decode() for t in trees],
                        tracked_bytes=union_bytes(span for path in paths for span in extents(path)))
        before = inspect()
        assert before["statuses"] == [""] * 8 + [" M file-0000\n"]
        run(binary, "register", main)
        options = ["--backlog"] if backlog else []

        def tick():
            start = time.monotonic()
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            invocation = [binary, "maintain", *options]
            if systemd:
                runtime = f"/run/user/{os.getuid()}"
                manager = dict(PATH="/usr/bin:/bin", XDG_RUNTIME_DIR=runtime,
                               DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
                unit = ["systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect",
                        "--property=Nice=15", "--property=IOSchedulingClass=idle",
                        "/usr/bin/env", "-i", *(f"{k}={v}" for k,v in env.items()), *invocation]
                data = subprocess.run(unit, env=manager, check=True, capture_output=True, timeout=120).stdout
            else:
                data = run("nice", "-n", "15", "ionice", "-c", "3", *invocation)
            reports = [json.loads(line) for line in data.splitlines()]
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            assert 1 <= len(reports) <= (8 if backlog else 1)
            assert all(r["status"] == "limited" for r in reports[:-1])
            assert all(r["files_checked"] <= 2048 and r["reindexed_worktrees"] <= 2 and
                       r["bytes_submitted"] + r["bytes_skipped_mapped_shared"] <= 128 << 20
                       for r in reports)
            return dict(reports=reports, wall_s=time.monotonic()-start,
                        cpu_s=(after.ru_utime-before.ru_utime) + (after.ru_stime-before.ru_stime),
                        input_blocks=after.ru_inblock-before.ru_inblock,
                        output_blocks=after.ru_oublock-before.ru_oublock)

        ticks = []
        start = time.monotonic()
        for _ in range(32):
            ticks.append(tick())
            if ticks[-1]["reports"][-1]["status"] in ("complete", "idle"):
                break
            assert ticks[-1]["reports"][-1]["status"] == "limited"
            time.sleep(delay)
        else:
            raise RuntimeError("backlog did not drain")
        elapsed = time.monotonic() - start
        idle = [tick() for _ in range(5)]
        assert all(len(item["reports"]) == 1 and item["reports"][0]["status"] == "idle" for item in idle)
        after = inspect()
        assert after["sha256"] == before["sha256"] and after["statuses"] == before["statuses"]
        assert after["tracked_bytes"] < before["tracked_bytes"] / 8
        return dict(mode="backlog" if backlog else "single", ticks=ticks, idle=idle,
                    elapsed_s=elapsed, before=before, after=after)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("binary", "scratch", "output"):
        parser.add_argument("--"+flag, required=True, type=Path)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--systemd-smoke", action="store_true", help="exercise a disposable real user unit")
    parser.add_argument("--delay", type=float, default=0.250)
    args = parser.parse_args()
    binary = args.binary.resolve()
    results = dict(binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                   simulated_timer_interval_s=args.delay, trials=[])
    if args.systemd_smoke:
        row = trial(args.scratch, binary, True, args.delay, systemd=True)
        # RUSAGE_CHILDREN measures the client. The executing unit has another parent.
        for sample in row["ticks"] + row["idle"]:
            for key in ("cpu_s", "input_blocks", "output_blocks"):
                del sample[key]
        results.update(manager="systemd --user", trials=[row])
        args.output.write_text(json.dumps(results, indent=2)+"\n")
        sys.exit(0)
    for pair in range(args.pairs):
        for enabled in ([False, True] if pair % 2 == 0 else [True, False]):
            row = trial(args.scratch, binary, enabled, args.delay)
            row["pair"] = pair+1
            results["trials"].append(row)
            args.output.write_text(json.dumps(results, indent=2)+"\n")
            print(row["pair"], row["mode"], len(row["ticks"]), round(row["elapsed_s"], 3), flush=True)
