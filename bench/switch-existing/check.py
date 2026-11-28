"""Measure ordinary Git revision switches inside existing, independent worktrees."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import subprocess
import tarfile
import tempfile
import time


def run(args, env):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic_ns()
    proc = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    wall = (time.monotonic_ns() - start) / 1e6
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if proc.returncode:
        raise RuntimeError((args, proc.stderr.decode(errors="replace")))
    return proc.stdout, {"wall_ms": wall, "cpu_ms": 1000 * (
        after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime)}


def contents(directory, names):
    digest = hashlib.sha256()
    for name in names:
        path = directory / name
        mode = path.lstat().st_mode
        digest.update(mode.to_bytes(4, "little"))
        if path.is_symlink():
            digest.update(os.fsencode(path.readlink()))
        else:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def one(opts, folder, arm):
    repo, target = folder / "source", folder / "linked"
    home = folder / "home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(home), "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "STRATA_HOME": str(folder / "state"), "STRATA_TRACE": str(folder / "trace")}
    def git(path, *args):
        return run([opts.git, "-C", path, *args], env)
    run([opts.git, "init", "-qb", "main", repo], env)
    with tarfile.open(opts.fixture) as archive:
        names = []
        for member in archive:
            rel = Path(member.name)
            assert member.isfile() and not rel.is_absolute() and ".." not in rel.parts
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.extractfile(member).read())
            path.chmod(member.mode)
            names.append(rel)
    names.sort()
    assert len(names) == 256
    (repo / "link").symlink_to(names[0])
    (repo / names[0]).chmod(0o755)
    names.append(Path("link"))
    commits, expected = [], []
    for i in range(2):
        if i:
            for name in names[:-1:8]:
                with (repo / name).open("r+b") as data:
                    first = data.read(1)
                    data.seek(0)
                    data.write(bytes([first[0] ^ 1]))
            (repo / names[0]).chmod(0o644)
            (repo / "link").unlink()
            (repo / "link").symlink_to(names[1])
        git(repo, "add", ".")
        git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", str(i))
        commits.append(git(repo, "rev-parse", "HEAD")[0].decode().strip())
        expected.append(contents(repo, names))
    git(repo, "switch", "--detach", commits[0])
    checkout = ["-C", repo, "-c", "checkout.workers=0", "worktree", "add", "--detach", target, "HEAD"]
    state = {}
    if arm != "stock":
        run([opts.binary, "register", repo], env)
    if arm == "seed":
        data, state["warm"] = run([opts.binary, "warm"], env)
        assert json.loads(data)["warm"]
        _, state["create"] = run([opts.binary, "dispatch", opts.git, *checkout], env)
        assert (folder / "trace").read_text().splitlines().count("seed-hit") == 1
    else:
        _, state["create"] = run([opts.git, *checkout], env)
    if arm == "background":
        accepted = 0
        for _ in range(100):
            replies = [json.loads(line) for line in run([opts.binary, "maintain"], env)[0].splitlines()]
            accepted += sum(reply.get("bytes_accepted", 0) for reply in replies)
            if not any(reply["limited"] for reply in replies):
                break
        assert accepted >= 20_000_000 and not any(reply["limited"] for reply in replies)
        state["accepted"] = accepted
    (target / "untracked").write_text("local\n")
    rows = []
    for num in (1, 0, 1, 0):
        _, switch = git(target, "switch", "--detach", commits[num])
        status, first_status = git(target, "status", "--porcelain")
        assert status == b"?? untracked\n" and (target / "untracked").read_text() == "local\n"
        assert git(target, "rev-parse", "HEAD")[0].decode().strip() == commits[num]
        assert contents(target, names) == expected[num]
        rows.append({"target": num, "switch": switch, "first_status": first_status})
    assert contents(repo, names) == expected[0]
    return dict(arm=arm, setup=state, switches=rows, content_hashes=expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("fixture", "binary", "parent", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--git", type=Path, default=Path("/usr/bin/git"))
    parser.add_argument("--route", choices=["seed", "background"], required=True)
    parser.add_argument("--pairs", type=int, default=4)
    a = parser.parse_args()
    a.binary = a.binary.resolve(strict=True)
    assert a.pairs > 0
    data = {"platform": platform.platform(), "git": subprocess.check_output([a.git,"--version"],text=True).strip(),
            "binary_sha256": hashlib.sha256(a.binary.read_bytes()).hexdigest(), "runs": []}
    a.parent = a.parent.resolve(strict=True)
    for pair in range(a.pairs):
        for arm in (("stock", a.route) if pair % 2 == 0 else (a.route, "stock")):
            with tempfile.TemporaryDirectory(dir=a.parent) as tmp:
                folder = Path(tmp).resolve()
                try:
                    row = one(a, folder, arm)
                finally:
                    if arm == "seed" and (folder / "state" / "seeds").exists():
                        run([a.binary, "clear-seeds"], {"STRATA_HOME": str(folder / "state"),
                            "HOME": str(folder / "home"), "PATH": "/usr/bin:/bin"})
            row["pair"] = pair
            data["runs"].append(row)
            a.output.write_text(json.dumps(data,indent=2) + "\n")
    assert len({tuple(r["content_hashes"]) for r in data["runs"]}) == 1
    print(len(data["runs"]), "verified trials", flush=True)


if __name__ == "__main__":
    main()
