"""Compare ordinary Git and a prepared Anton checkout across packed Git workloads."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import resource
import subprocess
import tempfile
import time


WORKLOADS = (
    ("small", 16, 4096, False),
    ("text", 256, 16384, True),
    ("mixed-size", 128, 131072, False),
    ("large-binary", 32, 4 << 20, False),
)


def cpu_seconds():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def measure(command, env):
    cpu = cpu_seconds()
    start = time.monotonic_ns()
    result = subprocess.run(command, env=env, capture_output=True, check=True)
    return {
        "wall_ms": (time.monotonic_ns() - start) / 1e6,
        "cpu_ms": (cpu_seconds() - cpu) * 1000,
    }, result.stdout


def checksum(root, paths):
    digest = hashlib.sha256()
    for name in paths:
        digest.update((root / name).read_bytes())
    return digest.hexdigest()


def exercise(base, binary, git, spec, pairs):
    label, count, size, text = spec
    home, repo, target = base / "home", base / "repo", base / "worktree"
    home.mkdir()
    trace = base / "hits"
    env = dict(HOME=str(home), PATH=f"{git.parent}:/usr/bin:/bin", LANG="C", LC_ALL="C",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               STRATA_HOME=str(base / "state"), STRATA_TRACE=str(trace))
    native = [git, "-C", repo]
    measure([git, "init", "-q", "-b", "main", repo], env)
    rng = random.Random(501)
    paths = []
    for index in range(count):
        name = f"d{index % 8}/file-{index}"
        path = repo / name
        path.parent.mkdir(exist_ok=True)
        if text:
            words = [f"fn handler_{index}_{i}() {{ process({rng.randrange(1000)}); }}\n"
                     for i in range(256)]
            chunk = "".join(words).encode()
            data = (chunk * (1 + size // len(chunk)))[:size]
        else:
            data = rng.randbytes(size)
        path.write_bytes(data)
        paths.append(name)
    (repo / "link").symlink_to(paths[0])
    (repo / paths[0]).chmod(0o755)
    measure(native + ["add", "."], env)
    measure(native + ["-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                      "commit", "-qm", "fixture"], env)
    measure(native + ["repack", "-adq"], env)
    measure(native + ["branch", "bench"], env)
    digest = checksum(repo, paths)
    registered, _ = measure([binary, "register", repo], env)
    try:
        warm, output = measure([binary, "warm"], env)
        if not any(json.loads(line).get("warm") for line in output.splitlines()):
            raise ValueError("seed did not warm")
        rows = []
        order = [["stock", "anton"], ["anton", "stock"]] * (pairs // 2)
        random.Random(804).shuffle(order)
        for pair, arms in enumerate(order):
            for arm in arms:
                before = trace.stat().st_size if trace.exists() else 0
                prefix = [git] if arm == "stock" else [binary, "dispatch", git]
                create, _ = measure(prefix + ["-C", repo, "-c", "checkout.workers=0",
                                    "worktree", "add", "--lock", "--reason", "benchmark",
                                    "--", target, "bench"], env)
                after = trace.stat().st_size if trace.exists() else 0
                assert (after > before) == (arm == "anton")
                status, porcelain = measure([git, "-C", target, "status", "--porcelain"], env)
                assert not porcelain and os.readlink(target / "link") == paths[0]
                assert (target / paths[0]).stat().st_mode & 0o111
                assert checksum(target, paths) == digest
                rows.append(dict(pair=pair, arm=arm, create=create, first_status=status))
                measure(native + ["worktree", "unlock", target], env)
                measure(native + ["worktree", "remove", target], env)
        return dict(workload=label, files=count, file_bytes=size, payload_bytes=count * size,
                    git_pack_bytes=sum(p.stat().st_size for p in (repo / ".git/objects/pack").glob("*.pack")),
                    content_sha256=digest, register=registered, warm=warm, runs=rows)
    finally:
        measure([binary, "clear-seeds"], env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--git", type=Path, default=Path("/usr/bin/git"))
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=6)
    args = parser.parse_args()
    if args.pairs < 2 or args.pairs % 2:
        parser.error("use an even number of pairs")
    binary, git = args.binary.resolve(strict=True), args.git.resolve(strict=True)
    result = dict(system=platform.system(), architecture=platform.machine(), pairs=args.pairs,
                  git=subprocess.check_output([git, "--version"], text=True).strip(),
                  version=subprocess.check_output([binary, "--version"], text=True).strip(),
                  binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(), workloads=[])
    for spec in WORKLOADS:
        with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as tmp:
            result["workloads"].append(exercise(Path(tmp), binary, git, spec, args.pairs))
        args.output.write_text(json.dumps(result, indent=2) + "\n")
        print(spec[0], flush=True)


if __name__ == "__main__":
    main()
