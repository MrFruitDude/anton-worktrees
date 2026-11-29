"""Benchmark the full CLI checkout and its first native status on a private Btrfs or APFS fixture."""

import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import random
import platform
import plistlib
import resource
import shutil
import subprocess
import tempfile
import time


def execute(args, env):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter_ns()
    result = subprocess.run(args, env=env, check=True, capture_output=True)
    end = time.perf_counter_ns()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return result.stdout, dict(
        wall_ms=(end - start) / 1e6,
        cpu_ms=((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime))
        * 1000,
        inblock=after.ru_inblock - before.ru_inblock,
        oublock=after.ru_oublock - before.ru_oublock,
    )


def fixture(root, count):
    git = shutil.which("git")
    home, repo = root / "home", root / "repo"
    home.mkdir()
    env = dict(
        HOME=str(home),
        PATH=os.environ["PATH"],
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        LANG="C",
        LC_ALL="C",
    )

    def call(*args):
        return execute([git, "-C", repo, *args], env)[0]

    execute([git, "init", "-q", "-b", "main", repo], env)
    rng = random.Random(427)
    expected = {}
    for i in range(128):
        name = f"d{i % 8}/f{i}.bin"
        data = rng.randbytes(32768)
        p = repo / name
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(data)
        expected[name] = hashlib.sha256(data).digest()
    call("add", ".")
    call(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "one",
    )
    call("branch", "trial")
    head = call("rev-parse", "HEAD").strip()
    if count:
        packed = repo / ".git/packed-refs"
        with packed.open("xb") as stream:
            stream.write(b"# pack-refs with: peeled fully-peeled sorted \n")
            for i in range(count):
                stream.write(
                    head + b" refs/tags/history/" + f"{i:06d}".encode() + b"\n"
                )
        assert (
            len(call("for-each-ref", "--format=%(refname)", "refs/tags").splitlines())
            == count
        )
    if platform.system() == "Darwin":
        device = (
            subprocess.check_output(["df", "-P", str(root)], text=True)
            .splitlines()[-1]
            .split()[0]
        )
        info = plistlib.loads(
            subprocess.check_output(["diskutil", "info", "-plist", device])
        )
        assert info["FilesystemType"] == "apfs"
    else:
        fs = subprocess.check_output(
            ["findmnt", "-n", "-o", "FSTYPE", "-T", str(root)], text=True
        ).strip()
        assert fs == "btrfs"
    return git, repo, env, expected


def benchmark(root, count, binaries):
    git, repo, env, expected = fixture(root, count)

    def call(*args):
        return execute([git, "-C", repo, *args], env)[0]

    envs = {}
    for name, b in binaries.items():
        e = dict(
            env,
            STRATA_HOME=str(root / name),
            STRATA_TRACE=str(root / (name + ".trace")),
        )
        execute([b, "register", repo], e)
        warm = execute([b, "warm"], e)[0]
        assert any(json.loads(line).get("warm") for line in warm.splitlines())
        envs[name] = e
    dst = root / "wt"
    rows = []
    orders = list(itertools.permutations(["stock", "baseline", "candidate"])) * 2
    for idx, order in enumerate(orders):
        for name in order:
            e = envs.get(name, env)
            trace = Path(e.get("STRATA_TRACE", root / "unused"))
            pre = trace.read_text().splitlines() if trace.exists() else []
            prefix = [git] if name == "stock" else [binaries[name], "dispatch", git]
            _, create = execute(
                [*prefix, "-C", repo, "worktree", "add", "--", dst, "trial"], e
            )
            clean, status = execute([git, "-C", dst, "status", "--porcelain"], env)
            assert clean == b""
            after = trace.read_text().splitlines() if trace.exists() else []
            assert after == pre + ([] if name == "stock" else ["seed-hit"])
            assert all(
                hashlib.sha256((dst / n).read_bytes()).digest() == h
                for n, h in expected.items()
            )
            assert (
                execute([git, "-C", dst, "symbolic-ref", "HEAD"], env)[0].strip()
                == b"refs/heads/trial"
            )
            p = dst / next(iter(expected))
            b = p.read_bytes()
            p.write_bytes(bytes([b[0] ^ 1]) + b[1:])
            assert execute([git, "-C", dst, "status", "--porcelain"], env)[
                0
            ].startswith(b" M ")
            assert (repo / next(iter(expected))).read_bytes() == b
            call("worktree", "remove", "--force", dst)
            rows.append(
                dict(
                    block=idx + 1,
                    arm=name,
                    create=create,
                    first_status=status,
                    seed_hit=name != "stock",
                )
            )
        print("packed tags", count, "block", idx + 1, flush=True)
    for n, b in binaries.items():
        execute([b, "clear-seeds"], envs[n])
    return dict(
        packed_tags=count,
        files=128,
        payload_bytes=4194304,
        verified_contents_and_edits=True,
        rows=rows,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("scratch", "baseline", "candidate", "output"):
        p.add_argument("--" + k, required=True, type=Path)
    a = p.parse_args()
    bins = {k: getattr(a, k).resolve(strict=True) for k in ("baseline", "candidate")}
    result = dict(
        status="RUNNING",
        git=subprocess.check_output(["git", "--version"], text=True).strip(),
        binaries={
            k: hashlib.sha256(b.read_bytes()).hexdigest() for k, b in bins.items()
        },
        runs=[],
    )
    for count in (0, 20000, 100000):
        with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
            result["runs"].append(benchmark(Path(tmp).resolve(), count, bins))
        a.output.write_text(json.dumps(result, indent=2) + "\n")
    result["status"] = "COMPLETE"
    a.output.write_text(json.dumps(result, indent=2) + "\n")
