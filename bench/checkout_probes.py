"""Compare prepared native checkout latency for two Anton builds and stock Git."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import resource
import shutil
import statistics
import subprocess
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sequential", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--attached", action="store_true",
                        help="use T3's locked checkout of an existing branch")
    args = parser.parse_args()
    bins = {"stock": shutil.which("git"), "sequential": str(args.sequential.resolve()),
            "candidate": str(args.candidate.resolve())}
    with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as tmp:
        root = Path(tmp)
        repo = root / "fixture"
        trace = root / "trace"
        env = dict(PATH=os.path.dirname(bins["stock"])+":/usr/bin:/bin", HOME=tmp, LC_ALL="C",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", STRATA_HOME=str(root/"state"),
                   STRATA_TRACE=str(trace))

        def run(*cmd):
            return subprocess.run(cmd, check=True, env=env, capture_output=True).stdout

        def cpu():
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            return usage.ru_utime + usage.ru_stime

        def measure(*cmd):
            start_cpu, start = cpu(), time.monotonic_ns()
            output = run(*cmd)
            return {"wall_ms": (time.monotonic_ns()-start)/1e6, "cpu_ms": (cpu()-start_cpu)*1e3}, output

        rng = random.Random(904)
        run(bins["stock"], "init", "-q", repo)
        for i in range(128):
            (repo / f"f{i}").write_bytes(rng.randbytes(131072))
        run(bins["stock"], "-C", repo, "add", ".")
        run(bins["stock"], "-C", repo, "-c","user.name=Test","-c","user.email=t@example.invalid",
            "commit","-qm","fixture")
        add_args = ["worktree", "add", "--detach"]
        reference = "HEAD"
        if args.attached:
            reference = "bench"
            run(bins["stock"], "-C", repo, "branch", reference)
            add_args = ["-c", "checkout.workers=0", "worktree", "add", "--lock",
                        "--reason", "t3-benchmark", "--"]
        try:
            run(bins["candidate"], "register", repo)
            assert json.loads(run(bins["candidate"],"warm"))["warm"]
            rows = []
            for trial in range(args.rounds + 1):
                order = list(bins)
                rng.shuffle(order)
                for arm in order:
                    target = root / "worktree"
                    prefix = [bins[arm]] if arm=="stock" else [bins[arm], "dispatch", bins["stock"]]
                    before = trace.stat().st_size if trace.exists() else 0
                    create, _ = measure(*prefix, "-C", repo, *add_args, target, reference)
                    after = trace.stat().st_size if trace.exists() else 0
                    assert (after > before) == (arm != "stock"), (trial, arm)
                    status, changes = measure(bins["stock"],"-C",target,"status","--porcelain")
                    assert not changes
                    if trial:
                        rows.append({"trial":trial,"arm":arm,"create":create,"first_status":status})
                    if args.attached:
                        run(bins["stock"], "-C", repo, "worktree", "unlock", target)
                    run(bins["stock"],"-C",repo,"worktree","remove",target)
        finally:
            run(bins["candidate"],"clear-seeds")
        result = dict(host=platform.system(), architecture=platform.machine(), git=run(bins["stock"],"--version").decode().strip(),
                      files=128,bytes_per_file=131072,rounds=args.rounds,attached=args.attached,trace_verified=True,
                      sha256={arm:hashlib.sha256(Path(binary).read_bytes()).hexdigest() for arm,binary in bins.items()},runs=rows)
        args.output.write_text(json.dumps(result,indent=2)+"\n")
        for arm in bins:
            print(arm, {p:round(statistics.median(r[p]["wall_ms"] for r in rows if r["arm"]==arm),2)
                        for p in ["create","first_status"]})


if __name__=="__main__":
    main()
