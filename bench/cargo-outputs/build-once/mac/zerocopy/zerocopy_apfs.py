"""Compare 12 actual offline zerocopy release builds on each private APFS image."""
import argparse
import concurrent.futures
import ctypes
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import time
import tomllib

import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]

from cache_trial_mac import SYSTEM_PATH, clone_id, digest, measure, output, write
from zerocopy_trial import NAME, VERSION, build

CHECKSUM = "cba8a86aee14fc8cc6c208af60854b3d4ab7185a9a369a12c648faa2716ff42a"
KEYS = ("Bytes (Write)", "Operations (Write)", "Bytes (Read)", "Operations (Read)")
LIB = ctypes.CDLL(None, use_errno=True)


def cmd(*args):
    return subprocess.check_output(args, timeout=60)


class Image:
    def __init__(self, root):
        self.path = root / "private.sparseimage"
        self.mount = root / "mount"
        self.mount.mkdir()
        self.attached = False
        cmd("/usr/bin/hdiutil", "create", "-quiet", "-size", "512m", "-fs", "APFS",
            "-type", "SPARSE", self.path)

    def attach(self):
        cmd("/usr/sbin/diskutil", "image", "attach", "--nobrowse", "--mountOptions",
            "owners,noatime", "--mountPoint", self.mount, self.path)
        self.attached = True

    def detach(self):
        if self.attached:
            cmd("/usr/bin/hdiutil", "detach", "-quiet", self.mount)
            self.attached = False

    def container(self):
        info = plistlib.loads(cmd("/usr/sbin/diskutil", "info", "-plist", self.mount))
        ref = info["APFSContainerReference"]
        [item] = plistlib.loads(cmd("/usr/sbin/diskutil", "apfs", "list", "-plist", ref))["Containers"]
        return item

    def used(self):
        self.detach()
        self.attach()
        item = self.container()
        return item["CapacityCeiling"] - item["CapacityFree"]

    def disk(self):
        [store] = self.container()["PhysicalStores"]
        return plistlib.loads(cmd("/usr/sbin/diskutil", "info", "-plist", store["DeviceIdentifier"]))["ParentWholeDisk"]

    def counters(self, disk):
        assert LIB.sync_volume_np(os.fsencode(self.mount), 1) == 0
        def nodes(node):
            yield node
            for child in node.get("IORegistryEntryChildren", []):
                yield from nodes(child)
        drivers = plistlib.loads(cmd("/usr/sbin/ioreg", "-l", "-r", "-c", "IOBlockStorageDriver", "-a"))
        matches = [
            node["Statistics"] for driver in drivers for node in nodes(driver)
            if all(key in node.get("Statistics", {}) for key in KEYS)
            and any(child.get("BSD Name") == disk and child.get("Whole") for child in nodes(node))
        ]
        if len(matches) == 1:
            return {k: matches[0][k] for k in KEYS}
        return None


def trial(image, cargo, public_cache, seeded, count):
    root = image.mount
    (root / ".metadata_never_index").touch()
    (root / ".fseventsd").mkdir(exist_ok=True)
    (root / ".fseventsd/no_log").touch()
    control = root / ".io-control"
    disk = image.disk()
    cal_start = image.counters(disk)
    with control.open("wb") as f:
        f.write(os.urandom(1 << 20))
        f.flush()
        os.fsync(f.fileno())
    cal_end = image.counters(disk)
    control.unlink()
    calibration = delta(cal_start, cal_end)
    calibrated = calibration is not None and calibration["Bytes (Write)"] >= 1 << 20
    retained = {"empty": image.used()}
    disk = image.disk()
    before = image.counters(disk) if calibrated else None
    started = time.monotonic_ns()
    src, seed, registry, home = (root / name for name in ("source", "seed", "registry", "home"))
    env = dict(PATH=f"{cargo.parent}:{SYSTEM_PATH}", HOME=str(home), CARGO_HOME=str(registry),
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", LANG="C", LC_ALL="C",
               GIT_AUTHOR_DATE="2000-01-01T00:00:00Z", GIT_COMMITTER_DATE="2000-01-01T00:00:00Z")

    def git(*args, cwd=src):
        return output(["git", *args], cwd, env)

    def code(tree, integer):
        write(tree / "src/main.rs", 'use zerocopy::IntoBytes; '
              f'fn main() {{ println!("{{}} {{}}", {integer}, [98u8,99].as_bytes()[0]); }}\n')

    home.mkdir()
    shutil.copytree(public_cache, registry)
    git("init", "-q", "-b", "main", src, cwd=root)
    write(src / "Cargo.toml", '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
          f'[dependencies]\n{NAME}="={VERSION}"\n')
    code(src, 11)
    write(src / ".gitignore", "/target/\n")
    output(["cargo", "generate-lockfile", "--offline"], src, env)
    lock = src / "Cargo.lock"
    assert any(r["name"] == NAME and r["version"] == VERSION and r["checksum"] == CHECKSUM
               for r in tomllib.loads(lock.read_text())["package"])
    git("add", ".")
    git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    trees = [root / f"tree-{number:02}" for number in range(1, count + 1)]
    for tree in trees:
        git("worktree", "add", "-q", "--detach", tree, "HEAD")
    prep = None
    clones, builds, artifacts = [], [], []
    if seeded:
        prep, _ = build(src, dict(env,CARGO_BUILD_BUILD_DIR=str(seed)), "release", only=True)
        assert not prep["dependency_fresh"]
        (seed_lib,) = (seed / "release/deps").glob("libzerocopy-*.rlib")
        artifacts.append(seed_lib)
    for tree in trees:
        if seeded:
            clone, _ = measure(["/bin/cp", "-cRp", seed, tree / "target"], root, env)
            clones.append(clone)
        stats, library = build(tree, env, "release")
        builds.append(stats)
        artifacts.append(library)
    elapsed = round((time.monotonic_ns() - started) / 1e6, 2)
    after = image.counters(disk) if calibrated else None
    retained["after_initial_builds"] = image.used()
    witnesses = [{"size": lib.stat().st_size, "inode": lib.stat().st_ino,
                  "sha256": digest(lib), "apfs": clone_id(lib)} for lib in artifacts]
    assert len({item["inode"] for item in witnesses}) == len(witnesses)
    assert all(b["dependency_fresh"] == seeded for b in builds)
    if seeded:
        assert len({item["sha256"] for item in witnesses}) == 1
        clone_ids = {item["apfs"].get("id", 0) for item in witnesses}
        assert len(clone_ids) == 1 and next(iter(clone_ids)) > 0

    def product(tree):
        return output([tree / "target/release/app"], tree, env)

    initial = [product(tree) for tree in trees]
    assert initial == ["11 98"] * count
    a, b = trees[:2]
    code(a, 12)
    code(b, 13)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        edits = [pool.submit(build, tree, env, "release") for tree in (a,b)]
        edited_builds = [job.result()[0] for job in edits]
    actual = [product(a), product(b)]
    assert actual == ["12 98", "13 98"]
    output(["cargo", "clean", "--offline"], a, env)
    survivor = build(b, env, "release")[0]
    assert product(b) == "13 98" and survivor["dependency_fresh"]
    return dict(policy="seed" if seeded else "stock", trees=count, retained=retained,
                retained_delta=retained["after_initial_builds"]-retained["empty"],
                fixture_commit=git("rev-parse", "HEAD"), lockfile_sha256=digest(lock),
                wall_ms=elapsed, prep=prep, clones=clones, builds=builds, artifacts=witnesses,
                initial=initial, edited_builds=edited_builds, edited_outputs=actual, survivor=survivor,
                io_calibration=calibration, io=delta(before, after), image_disk=disk)


def delta(a, b):
    if a is None or b is None:
        return None
    result = {key: b[key] - a[key] for key in KEYS}
    assert all(value >= 0 for value in result.values())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("cargo","public-cache","parent","output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--count", type=int, default=12)
    args = parser.parse_args()
    result = dict(cargo=cmd(args.cargo,"-V").decode().strip(), macos=cmd("/usr/bin/sw_vers").decode().strip(),
                  cpu=cmd("/usr/sbin/sysctl","-n","machdep.cpu.brand_string").decode().strip(),
                  git=cmd("/opt/homebrew/bin/git","--version").decode().strip(),
                  dependency=f"{NAME} {VERSION}", dependency_sha256=CHECKSUM, runs=[])
    for seeded in (False,True,True,False):
        with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as directory:
            image = Image(Path(directory))
            try:
                image.attach()
                row = trial(image,args.cargo,args.public_cache.resolve(),seeded,args.count)
                result["runs"].append(row)
                args.output.write_text(json.dumps(result,indent=2)+"\n")
                print(row["policy"],row["wall_ms"],row["retained_delta"],row["io"],flush=True)
            finally:
                image.detach()


if __name__ == "__main__":
    main()
