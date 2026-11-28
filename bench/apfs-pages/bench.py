"""Run on Darwin, against the patched Anton qualify binary. Uses private disk images only."""

import argparse
import ctypes as C
import errno
import hashlib
import json
import os
import platform
import plistlib
import resource
import stat
import subprocess
import tempfile
import time
from pathlib import Path

GIT = "/usr/bin/git"
MIB = 1 << 20
LIB = C.CDLL(None, use_errno=True)
NOFOLLOW = 1


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def run(*args, env=None):
    p = subprocess.run(args, env=env, capture_output=True)
    if p.returncode:
        raise RuntimeError(
            f"{args[0]} {args[1]} exit {p.returncode}: {p.stderr.decode(errors='replace')}"
        )
    return p.stdout


def git(repo, *args, env):
    return run(GIT, "-C", repo, *args, env=env)


def timed(*args, env):
    def counters():
        r = resource.getrusage(resource.RUSAGE_CHILDREN)
        return r.ru_utime, r.ru_stime

    user, system = counters()
    start = time.perf_counter()
    out = run(*args, env=env)
    elapsed = time.perf_counter() - start
    u, s = counters()
    return dict(
        wall_s=elapsed,
        user_s=u - user,
        system_s=s - system,
        output=out.decode().strip(),
    )


def fixture(repo, env, page_fixture=None, *, mixed=False):
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main", env=env)
    (repo / "assets").mkdir()
    for idx in range(32):
        (repo / "assets" / f"blob-{idx:02}").write_bytes(
            hashlib.shake_256(f"immutable {idx}".encode()).digest(512 * 1024)
        )
    for n in ["same-size", "script", "stage-me", "rename-0", "remove-0", "swap"]:
        (repo / n).write_text(n + "\n")
    (repo / "link").symlink_to("same-size")
    shas = []
    for i in range(4):
        if i and (page_fixture is None or mixed):
            (repo / "same-size").write_bytes(bytes([65 + i]) * 10)
            (repo / "script").chmod(0o755 if i % 2 else 0o644)
            (repo / f"rename-{i - 1}").rename(repo / f"rename-{i}")
            (repo / f"remove-{i - 1}").unlink()
            (repo / f"remove-{i}").write_bytes(bytes([i]) * 17)
            (repo / "link").unlink()
            (repo / "link").symlink_to(f"rename-{i}")
            swap = repo / "swap"
            if i == 1:
                swap.unlink()
                swap.mkdir()
                (swap / "nested").write_text("nested")
            elif i == 2:
                (swap / "nested").unlink()
                swap.rmdir()
                swap.symlink_to("script")
            else:
                swap.unlink()
                swap.write_text("regular")
        if page_fixture:
            page_fixture(repo, i)
            if i >= 2:
                git(repo, "reset", "--soft", shas[0], env=env)
        git(repo, "add", "-A", env=env)
        git(repo, "commit", "-qm", f"revision {i}", env=env)
        shas.append(git(repo, "rev-parse", "HEAD", env=env).decode().strip())
        if page_fixture:
            git(repo, "tag", f"page-rev-{i}", shas[-1], env=env)
    return shas


def xattrs(p):
    path = os.fsencode(p)
    size = LIB.listxattr(path, None, 0, NOFOLLOW)
    require(size >= 0, f"listxattr {p}: {C.get_errno()}")
    buf = C.create_string_buffer(size)
    require(LIB.listxattr(path, buf, size, NOFOLLOW) == size, "unstable xattr list")
    result = []
    for name in sorted(filter(None, buf.raw.split(b"\0"))):
        size = LIB.getxattr(path, name, None, 0, 0, NOFOLLOW)
        require(size >= 0, "unreadable xattr")
        value = C.create_string_buffer(size)
        require(
            LIB.getxattr(path, name, value, size, 0, NOFOLLOW) == size, "unstable xattr"
        )
        result.append((name, value.raw))
    return tuple(result)


def acl(p):
    LIB.acl_get_link_np.restype = C.c_void_p
    ptr = LIB.acl_get_link_np(os.fsencode(p), 0x100)
    if not ptr:
        require(C.get_errno() == errno.ENOENT, f"unknown ACL for {p}: {C.get_errno()}")
        return b""
    buf = None
    try:
        LIB.acl_to_text.restype = C.c_void_p
        buf = LIB.acl_to_text(C.c_void_p(ptr), None)
        require(buf, "ACL decode")
        return C.string_at(buf)
    finally:
        if buf:
            LIB.acl_free(C.c_void_p(buf))
        LIB.acl_free(C.c_void_p(ptr))


def manifest(path, *, pristine=False, seed=False):
    result = {}
    for p in [path, *sorted(path.rglob("*"))]:
        rel = str(p.relative_to(path))
        if rel == ".git":
            continue
        s = p.lstat()
        flags = s.st_flags
        if seed:
            require(flags & 2, f"unsealed {p}")
            flags &= ~2
        payload = (
            os.readlink(p)
            if stat.S_ISLNK(s.st_mode)
            else hashlib.sha256(p.read_bytes()).digest()
            if stat.S_ISREG(s.st_mode)
            else None
        )
        value = (s.st_mode, s.st_uid, s.st_gid, flags, xattrs(p), acl(p), payload)
        if pristine:
            value += (
                s.st_dev,
                s.st_ino,
                s.st_nlink,
                s.st_size,
                s.st_ctime_ns,
                s.st_mtime_ns,
                s.st_birthtime,
                s.st_atime_ns,
            )
        result[rel] = value
    return result


def compare(actual, expected, what):
    require(
        actual.keys() == expected.keys(),
        f"{what} paths differ: {actual.keys() ^ expected.keys()}",
    )
    for key in expected:
        if actual[key] != expected[key]:
            raise RuntimeError(
                f"{what} {key!r} mismatch: {actual[key]!r} vs {expected[key]!r}"
            )


def capacity(mount):
    info = plistlib.loads(run("diskutil", "info", "-plist", mount))
    container = info["APFSContainerReference"]
    [entry] = plistlib.loads(run("diskutil", "apfs", "list", "-plist", container))[
        "Containers"
    ]
    require(entry["ContainerReference"] == container, "unexpected APFS container")
    return entry["CapacityCeiling"] - entry["CapacityFree"]


class Image:
    def __init__(self, folder):
        self.path = folder / "private.sparseimage"
        self.mount = folder / "mount"
        self.mount.mkdir()
        self.attached = False
        run(
            "hdiutil",
            "create",
            "-quiet",
            "-size",
            "512m",
            "-fs",
            "APFS",
            "-type",
            "SPARSE",
            self.path,
        )

    def attach(self):
        run(
            "diskutil",
            "image",
            "attach",
            "--nobrowse",
            "--mountOptions",
            "owners,noatime",
            "--mountPoint",
            self.mount,
            self.path,
        )
        self.attached = True

    def detach(self):
        if self.attached:
            run("hdiutil", "detach", "-quiet", self.mount)
            self.attached = False

    def sample(self):
        self.detach()
        self.attach()
        return capacity(self.mount)


def arm(folder, origin, revs, mode, binary, env, witness, io_probe=None):
    if mode in {"adjacent", "pages"}:
        env = dict(env, QUALIFY_NATIVE_TIMES="1")
    folder.mkdir()
    image = Image(folder)
    try:
        image.attach()
        root = image.mount
        (root / ".metadata_never_index").touch()
        (root / ".fseventsd").mkdir(exist_ok=True)
        (root / ".fseventsd/no_log").touch()
        repo, cache = root / "repo", root / "seeds"
        usage = {"empty": image.sample()}
        run(GIT, "clone", "-q", "--no-local", origin, repo, env=env)
        usage["source"] = image.sample()
        io = {}
        if io_probe:
            io_probe.control(root)
            warm_start = io_probe.counters(root)
        sealed, warm, adds = {}, [], []
        for i, rev in enumerate(revs):
            phase = "adjacent" if mode == "pages" else mode
            phase = phase if i else "exact"
            warm_env = dict(env)
            if i and io_probe:
                warm_env["QUALIFY_BASE_COMMIT"] = revs[i - 1]
            if mode == "pages":
                warm_env["QUALIFY_PAGES"] = "1"
            warm.append(
                timed(
                    binary,
                    phase,
                    GIT,
                    repo,
                    cache,
                    rev,
                    env=dict(warm_env, QUALIFY_INODE_PROBE="1")
                    if witness
                    else warm_env,
                )
            )
            bundles = set(cache.glob("rust-v1/*/*/tree"))
            [new] = bundles - sealed.keys()
            for old, saved in sealed.items():
                compare(
                    manifest(old.parent, pristine=True), saved, "prior bundle at warm"
                )
            sealed[new] = manifest(new.parent, pristine=True)
            require(
                all(p.lstat().st_flags & 2 for p in [new, *new.rglob("*")]),
                "immutable flags missing",
            )
        if io_probe:
            io["warm"] = io_probe.delta(warm_start, io_probe.counters(root))
            io["data_sharing"] = io_probe.sharing(list(sealed))
            io["control"] = io_probe.control_data
        usage["after_warm"] = image.sample()
        if io_probe:
            add_start = io_probe.counters(root)
        trees, creation_bounds = [], {}
        for i, rev in enumerate(revs):
            for j in range(3):
                wt = root / f"wt-{i}-{j}"
                start = time.time_ns()
                adds.append(timed(binary, "add", GIT, repo, cache, rev, wt, env=env))
                creation_bounds[wt] = (start, time.time_ns())
                trees.append(wt)
        if io_probe:
            io["create"] = io_probe.delta(add_start, io_probe.counters(root))
        usage["after_create"] = image.sample()
        if io_probe:
            io["two_files_unique_physical_bytes"] = io_probe.unique_payload(
                [repo, *sealed, *trees]
            )

        check_env = dict(env, GIT_OPTIONAL_LOCKS="0")
        reg = git(repo, "worktree", "list", "--porcelain", "-z", env=check_env)
        require(
            {os.fsdecode(r[9:]) for r in reg.split(b"\0") if r.startswith(b"worktree ")}
            == {str(p) for p in [repo, *trees]},
            "unexpected registration",
        )
        # Independent Git checkouts outside the measured volume. Same host, APFS, umask and user.
        control_area = folder / "oracles"
        control_area.mkdir()
        os.chown(control_area, -1, root.stat().st_gid)
        controls = control_area / "controls"
        run(GIT, "clone", "-q", "--no-local", origin, controls, env=env)
        checks = []
        for i, (rev, seed) in enumerate(zip(revs, sealed)):
            oracle = control_area / f"native-{i}"
            native_lo = time.time_ns()
            git(controls, "worktree", "add", "--detach", oracle, rev, env=env)
            native_hi = time.time_ns()
            expected = manifest(oracle)
            compare(manifest(seed, seed=True), expected, "sealed tree vs native")
            stage = git(oracle, "ls-files", "--stage", "-z", env=check_env)
            seed_index = (seed.parent / "index").read_bytes()
            blank = folder / f"blank-{i}"
            git(controls, "read-tree", rev, env=dict(env, GIT_INDEX_FILE=str(blank)))
            require(
                blank.read_bytes() == seed_index,
                "seed index differs from fresh read-tree",
            )
            counts = {
                "clean": 0,
                "dirty": 0,
                "index_identical_to_blank": 0,
                "leaf_mtime_in_creation_window": 0,
                "leaf_count": 0,
                "directory_mtime_before_creation": 0,
                "directory_count": 0,
            }
            native_dirs = [
                (oracle / name).lstat()
                for name in expected
                if stat.S_ISDIR((oracle / name).lstat().st_mode)
            ]
            counts["native_dirs_in_creation_window"] = sum(
                native_lo <= d.st_mtime_ns <= native_hi for d in native_dirs
            )
            counts["native_dirs"] = len(native_dirs)
            for j in range(3):
                wt = root / f"wt-{i}-{j}"
                compare(manifest(wt), expected, "public tree vs native")
                require(
                    git(wt, "rev-parse", "HEAD", env=check_env).strip() == rev.encode(),
                    "wrong HEAD",
                )
                head = Path(
                    os.fsdecode(
                        git(
                            wt, "rev-parse", "--absolute-git-dir", env=check_env
                        ).strip()
                    )
                )
                require((head / "HEAD").read_text().strip() == rev, "not detached")
                require(
                    (head / "index").read_bytes() == seed_index,
                    "initial index not blank",
                )
                counts["index_identical_to_blank"] += 1
                require(
                    git(wt, "ls-files", "--stage", "-z", env=check_env) == stage,
                    "index stage mismatch",
                )
                require(
                    git(wt, "status", "--porcelain=v1", "-z", env=check_env) == b"",
                    "not clean",
                )
                counts["clean"] += 1
                lo, hi = creation_bounds[wt]
                for name in expected:
                    s = (wt / name).lstat()
                    if stat.S_ISDIR(s.st_mode):
                        counts["directory_count"] += 1
                        counts["directory_mtime_before_creation"] += s.st_mtime_ns < lo
                    else:
                        counts["leaf_count"] += 1
                        counts["leaf_mtime_in_creation_window"] += (
                            lo <= s.st_mtime_ns <= hi
                        )
                # Same-size, restored mtime, different byte in each writable worktree.
                for path in [wt, oracle]:
                    f = path / "same-size"
                    prior = f.stat()
                    contents = f.read_bytes()
                    with f.open("r+b") as h:
                        h.write(bytes([contents[0] ^ (j + 1)]))
                    os.utime(f, ns=(prior.st_atime_ns, prior.st_mtime_ns))
                    (path / "stage-me").write_text(f"staged {i}/{j}\n")
                    git(path, "add", "--", "stage-me", env=env)
                for cmd in [
                    ("status", "--porcelain=v1", "-z"),
                    ("ls-files", "--stage", "-z"),
                    ("diff", "--binary"),
                    ("diff", "--cached", "--binary"),
                ]:
                    got = git(wt, *cmd, env=check_env)
                    require(
                        got == git(oracle, *cmd, env=check_env), f"dirty parity {cmd}"
                    )
                    if cmd[0] == "status":
                        require(
                            set(got.split(b"\0"))
                            == {b"", b" M same-size", b"M  stage-me"},
                            "missing dirty path",
                        )
                counts["dirty"] += 1
                git(oracle, "reset", "--hard", "-q", rev, env=env)
            checks.append(counts)
        usage["after_edits"] = image.sample()
        for old, saved in sealed.items():
            compare(
                manifest(old.parent, pristine=True), saved, "prior bundle after edits"
            )
        require(
            git(repo, "status", "--porcelain=v1", "-z", env=check_env) == b"",
            "source dirty",
        )
        # Detect a later sibling edit propagating backwards.
        for i, seed in enumerate(sealed):
            base = (seed / "same-size").read_bytes()
            for j in range(3):
                require(
                    (root / f"wt-{i}-{j}" / "same-size").read_bytes()
                    == bytes([base[0] ^ (j + 1)]) + base[1:],
                    "shared user edits",
                )
        return dict(
            mode=mode,
            io=io,
            inode_probe=witness,
            capacity_bytes=usage,
            warm=warm,
            create=adds,
            checks=checks,
            sealed_bundles_stable=len(sealed),
        )
    finally:
        image.detach()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pairs", type=int, default=2)
    args = parser.parse_args()
    require(platform.system() == "Darwin", "macOS only")
    binary = args.binary.resolve()
    output = args.output.resolve()
    require(not output.exists(), "output already exists")
    os.umask(0o022)
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="fixture-") as d:
        base = Path(d).resolve()
        home = base / "home"
        home.mkdir(mode=0o700)
        env = dict(
            PATH="/usr/bin:/bin:/usr/sbin:/sbin",
            HOME=str(home),
            LANG="C",
            LC_ALL="C",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
            GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
            GIT_AUTHOR_NAME="Benchmark",
            GIT_AUTHOR_EMAIL="bench@example.invalid",
            GIT_COMMITTER_NAME="Benchmark",
            GIT_COMMITTER_EMAIL="bench@example.invalid",
        )
        origin = base / "origin"
        revs = fixture(origin, env)
        record = dict(
            os=platform.platform(),
            git=run(GIT, "--version").decode().strip(),
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            revisions=revs,
            arms=[],
        )
        for i in range(args.pairs):
            for mode in ["exact", "adjacent"] if i % 2 == 0 else ["adjacent", "exact"]:
                with tempfile.TemporaryDirectory(dir=base) as scratch:
                    print(f"Pair {i + 1} {mode}", flush=True)
                    row = arm(
                        Path(scratch) / "arm", origin, revs, mode, binary, env, False
                    )
                    record["arms"].append(dict(pair=i + 1, **row))
                    output.write_text(json.dumps(record, indent=2) + "\n")
        with tempfile.TemporaryDirectory(dir=base) as scratch:
            print("Independent unchanged-inode probe", flush=True)
            record["untimed_witness_arm"] = arm(
                Path(scratch) / "arm", origin, revs, "adjacent", binary, env, True
            )
        output.write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    main()
