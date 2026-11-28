"""Time isolated materialization stages on the pinned 1,615-file APFS fixture."""

import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import time

root = Path.cwd().resolve()
home = root / "fixture-home"
home.mkdir()
git = "/opt/homebrew/bin/git"
env = dict(
    HOME=str(home),
    PATH="/opt/homebrew/bin:/usr/bin:/bin",
    LANG="C",
    GIT_CONFIG_NOSYSTEM="1",
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_NO_LAZY_FETCH="1",
    GIT_ALLOW_PROTOCOL="",
)
archive = root / "fixture.tar.gz"
source, repo = root / "source", root / "fixture"
tree = "dc2bc7102cf41b0ebacbc8b0534d7baac7060d09"
cache = root / "profile/caches/worktree-checkouts"


def call(*args, e=env):
    return subprocess.check_output(args, env=e, stderr=subprocess.PIPE, timeout=120)


call(git, "init", "-qb", "main", source)
call("/usr/bin/tar", "-xzf", archive, "-C", source)
(source / "random.bin").write_bytes(
    hashlib.shake_256(b"Anton incompressible control").digest(1 << 20)
)
first = sorted(source.rglob("*.ts"))[0]
first.chmod(0o755)
(source / "link").symlink_to(first.relative_to(source))
call(git, "-C", source, "add", ".")
call(
    git,
    "-C",
    source,
    "-c",
    "user.name=Fixture",
    "-c",
    "user.email=fixture@example.invalid",
    "commit",
    "-qm",
    "fixture",
)
call(
    git,
    "clone",
    "--no-local",
    "-q",
    source,
    repo,
    e=env | {"GIT_ALLOW_PROTOCOL": "file"},
)
assert call(git, "-C", repo, "rev-parse", "HEAD^{tree}").decode().strip() == tree
paths = call(git, "-C", repo, "ls-files", "-z").decode().strip("\0").split("\0")
assert len(paths) == 1617


def manifest(base):
    h = hashlib.sha256()
    encoded = 0
    for name in paths:
        path = base / name
        info = path.lstat()
        data = os.fsencode(path.readlink()) if path.is_symlink() else path.read_bytes()
        h.update(
            os.fsencode(name)
            + b"\0"
            + str(info.st_mode).encode()
            + b"\0"
            + hashlib.sha256(data).digest()
        )
        encoded += bool(info.st_flags & 32)
    return h.hexdigest(), encoded


expected, _ = manifest(repo)
rows = []
encoded_control = None
for pair in range(6):
    order = ("native", "control", "candidate")
    if pair % 2:
        order = order[::-1]
    offset = (pair // 2) % 3
    order = order[offset:] + order[:offset]
    for arm in order:
        stage = cache / "bucket" / f".staging-{arm}{pair}"
        files = stage / "files"
        files.mkdir(parents=True)
        stage_env = env | {"GIT_INDEX_FILE": str(stage / "index")}
        args = [f"--git-dir={repo / '.git'}", f"--work-tree={files}"]
        start = time.monotonic()
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        if arm == "native":
            call(git, *args, "read-tree", "--reset", tree, e=stage_env)
            call(git, *args, "checkout-index", "--all", e=stage_env)
            stage_stats = {}
        else:
            stage_stats = json.loads(
                call(
                    root / arm / "writer",
                    cache,
                    files,
                    tree,
                    "parallel",
                    *args,
                    e=stage_env,
                )
            )
            selected = stage_stats["reused_paths"]
            assert 0 < selected < 1615 and selected + stage_stats[
                "native_paths"
            ] == len(paths), stage_stats
            if encoded_control is None:
                encoded_control = selected
            assert encoded_control == selected
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        elapsed_s = time.monotonic() - start
        digest, encoded = manifest(files)
        assert digest == expected and encoded == (
            0 if arm == "native" else encoded_control
        ), (arm, digest, expected, encoded)
        rows.append(
            dict(
                pair=pair,
                arm=arm,
                elapsed_s=elapsed_s,
                user_s=after.ru_utime - before.ru_utime,
                system_s=after.ru_stime - before.ru_stime,
                encoded_paths=encoded,
                stage_stats=stage_stats,
            )
        )
        shutil.rmtree(stage)
        print(pair, arm, round(elapsed_s, 4), flush=True)
data = dict(
    git=call(git, "--version").decode().strip(),
    system=call("sw_vers", "-productVersion").decode().strip(),
    arch=os.uname().machine,
    manifest=expected,
    tree=tree,
    archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
    binaries={
        arm: hashlib.sha256((root / arm / "writer").read_bytes()).hexdigest()
        for arm in ("control", "candidate")
    },
    rows=rows,
)
(root / "stage-times.json").write_text(json.dumps(data, indent=2) + "\n")
