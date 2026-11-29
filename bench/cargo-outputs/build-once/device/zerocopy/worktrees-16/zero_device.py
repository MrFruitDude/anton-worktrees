"""Sixteen real Cargo release worktrees on a fresh Btrfs disk per arm."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import traceback

HERE = Path(__file__).resolve().parent
GUEST = Path("/cargo-seed-kvm").exists()
sys.path[:0] = ["/bench"] if GUEST else [str(HERE.parents[1]), str(HERE.parents[2])]
import fair_trial as base
import zerocopy_trial as fixture

NAME = fixture.NAME
VERSION = fixture.VERSION
CHECKSUM = "cba8a86aee14fc8cc6c208af60854b3d4ab7185a9a369a12c648faa2716ff42a"
COUNT = 16
CARGO = base.CARGO
DISK = base.DISK
dio = base.dio


def guest():
    assert os.getpid() == 1
    os.environ["PATH"] = "/usr/bin:/bin"
    base.mount("proc", "/proc", "proc")
    base.mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        base.mount("devtmpfs", "/dev", "devtmpfs")
    base.mount("/dev/vdb", DISK, "btrfs")
    args = dict(x.split("=", 1) for x in Path("/proc/cmdline").read_text().split() if "=" in x)
    seeded = args["seed_policy"] == "seed"
    control = base.control()
    assert base.LIB.umount(os.fsencode(DISK)) == 0
    base.mount("/dev/vdb", DISK, "btrfs")
    row = dict(pair=int(args["seed_pair"]), policy=args["seed_policy"], trees=COUNT, profile="release",
               controls=control, retained={"empty": base.used()}, phases={},
               mount=next(line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                          if " /fixture " in line),
               cargo=subprocess.check_output([CARGO, "-V"], text=True).strip(),
               rustc=subprocess.check_output([CARGO.with_name("rustc"), "-Vv"], text=True).strip(),
               kernel=os.uname().release)
    work = DISK / "work"
    registry = work / "registry"
    src = work / "source"
    seed = work / "seed"
    trees = [work / f"tree-{i:02}" for i in range(1, COUNT + 1)]
    env = dict(PATH=f'{CARGO.parent}:{os.environ["PATH"]}', HOME=str(work/'home'),
               CARGO_HOME=str(registry), GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
               LANG='C', LC_ALL='C', GIT_AUTHOR_DATE='2026-11-28T00:00:00+00:00',
               GIT_COMMITTER_DATE='2026-11-28T00:00:00+00:00')
    boot_before = base.sample("vda")
    before = base.sample()
    began = time.monotonic()

    def phase(name, action):
        start = base.sample()
        begin = time.monotonic()
        result = action()
        row["phases"][name] = {"wall_ms": round((time.monotonic() - begin) * 1000, 2),
                               "observed_io": dio.delta(start, base.sample())}
        return result

    def command(*args, cwd=work):
        return fixture.output(list(args), cwd, env)

    def setup():
        work.mkdir()
        shutil.copytree("/zero-input", registry)
        command("git", "init", "-q", "-b", "main", src)
        fixture.write(src/'Cargo.toml', '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
                      f'[dependencies]\n{NAME}="={VERSION}"\n')
        fixture.write(src/'src/main.rs',
                      'use zerocopy::IntoBytes; fn main() { println!("{} {}", 11, [98u8,99].as_bytes()[0]); }\n')
        fixture.write(src/'.gitignore', '/target/\n')
        command("cargo", "generate-lockfile", "--offline", cwd=src)
        packages = tomllib.loads((src/"Cargo.lock").read_text())["package"]
        assert any(p["name"] == NAME and p["version"] == VERSION and p["checksum"] == CHECKSUM
                   for p in packages)
        command("git", "add", ".", cwd=src)
        command("git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "fixture", cwd=src)
        for tree in trees:
            command("git", "worktree", "add", "-q", "--detach", tree, "HEAD", cwd=src)
        row["commit"] = command("git", "rev-parse", "HEAD", cwd=src)
        row["lock_sha256"] = base.sha(src/"Cargo.lock")

    phase("setup_and_checkout", setup)
    seed_lib = None
    if seeded:
        prep, seed_lib = phase("seed_prep", lambda: fixture.build(
            src, dict(env, CARGO_BUILD_BUILD_DIR=str(seed)), "release", only=True))
        assert not prep["dependency_fresh"]
        assert {(unit["name"], tuple(unit["kind"])) for unit in prep["units"]} == {
            (NAME, ("lib",)), ("build-script-build", ("custom-build",)),
        }
        row["seed_prep"] = prep
    records = []
    for tree in trees:
        metrics = {"tree": tree.name}
        if seeded:
            metrics["clone"], _ = phase(f"{tree.name}/clone", lambda: fixture.measure(
                ["cp", "-a", "--reflink=always", seed, tree/"target"], work, env))
        metrics["build"], library = phase(f"{tree.name}/build", lambda: fixture.build(tree, env, "release"))
        assert metrics["build"]["dependency_fresh"] == seeded
        value = phase(f"{tree.name}/launch", lambda: command(tree/"target/release/app", cwd=tree))
        assert value == "11 98"
        metrics.update(value=value, library=library)
        records.append(metrics)

    phase("final_flush", lambda: dio.flush(DISK, True))
    row["retained"]["all_targets_and_optional_seed"] = base.used()
    natural_end = base.sample()
    row["total_data_device"] = dio.delta(before, natural_end)
    row["boot_device"] = dio.delta(boot_before, base.sample("vda"))
    row["wall_inclusive_ms"] = round((time.monotonic() - began) * 1000, 2)

    def proof(path):
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME), "rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return dict(sha256=digest, inode=path.stat().st_ino, size=path.stat().st_size,
                    extents=base.extent_map(path))

    for record in records:
        record["artifact"] = proof(record.pop("library"))
    live = [record["artifact"] for record in records]
    assert len({p["sha256"] for p in live}) == 1
    assert len({p["inode"] for p in live}) == COUNT
    assert len({p.stat().st_ino for t in trees if (p := t/"target/release/app").is_file()}) == COUNT
    if seeded:
        ident = row["seed_library"] = proof(seed_lib)
        assert all(p["sha256"] == ident["sha256"] and p["inode"] != ident["inode"]
                   and p["extents"] == ident["extents"] for p in live)
        assert all(extent[3] & 0x2000 for extent in ident["extents"])
    else:
        assert len({p["extents"][0][1] for p in live}) == COUNT
    row["proof_only_device_io"] = dio.delta(natural_end, base.sample())
    row["records"] = records
    print("ZEROCOPY " + json.dumps(row, separators=(",", ":")), flush=True)


def stage_into_boot(boot, tmp, registry, lock):
    def debugfs(command):
        return dio.run("debugfs", "-w", "-R", command, boot)

    assert b"Inode:" in dio.run("debugfs", "-R", "stat /cargo-seed-kvm", boot)
    zero_input = tmp / "zero-input"
    fixture.registry_files(registry, zero_input, tomllib.loads(lock.read_text()))
    for path in [zero_input, *sorted(zero_input.rglob("*"), key=lambda p: len(p.parts))]:
        target = "/" + str(path.relative_to(tmp))
        if path.is_dir():
            debugfs(f"mkdir {target}")
        else:
            debugfs(f"write {path} {target}")
    for path in (Path(__file__).resolve(), Path(fixture.__file__).resolve()):
        debugfs(f"write {path} /bench/{path.name}")
    init = tmp / "init"
    init.write_text("#!/bin/sh\nexport PATH=/usr/bin:/bin\nexec /usr/bin/python3 -B /bench/zero_device.py\n")
    init.chmod(0o755)
    debugfs("rm /init")
    debugfs(f"write {init} /init")


def host():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("qemu", "bios-dir", "kernel", "boot", "registry", "lock", "output"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--pairs", type=int, choices=(1, 2), default=2)
    parser.add_argument("--parent", type=Path, required=True)
    a = parser.parse_args()
    summary = dict(state="RUNNING", corpus=f"{NAME}={VERSION}", count=COUNT, runs=[],
                   machine=dict(zip(("sysname", "nodename", "release", "version", "machine"), os.uname())), kernel_sha256=base.sha(a.kernel),
                   source_registry_lock_sha256=base.sha(a.lock), runner_sha256=base.sha(Path(__file__)),
                   source_fixture_sha256=base.sha(Path(fixture.__file__)),
                   measurement="Fresh Btrfs /dev/vdb per arm, data-device sectors × 512 and real ops; "
                               "seed prep inclusive, verified after final syncfs and retained allocation snapshot",
                   scope="Networkless KVM virtual device, compiler/toolchain on ext4 /dev/vda")
    with tempfile.TemporaryDirectory(dir=a.parent, prefix="zerocopy-16-kvm-") as name:
        root = Path(name)
        boot = root/"boot.ext4"
        dio.run("cp", "--sparse=always", "--reflink=auto", a.boot, boot)
        stage_into_boot(boot, root, a.registry, a.lock)
        for pair, order in enumerate((("stock", "seed"), ("seed", "stock"))[:a.pairs]):
            for policy in order:
                disk = root/"fixture.btrfs"
                dio.create_disk(disk, 2 << 30, "mkfs.btrfs", "-q", "-f", "-m", "dup", "-d", "single")
                args = [a.qemu, "-L", a.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "2048",
                        "-smp", "2", "-display", "none", "-nodefaults", "-nic", "none",
                        "-serial", "stdio", "-no-reboot", "-kernel", a.kernel,
                        "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
                        "-drive", f"file={disk},format=raw,if=virtio,cache=none",
                        "-append", "root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 "
                                   f"seed_policy={policy} seed_pair={pair}"]
                print("start", pair, policy, flush=True)
                run = subprocess.run(args, text=True, errors="replace", capture_output=True, timeout=300)
                a.output.with_name(f"{pair}-{policy}.serial.log").write_text(run.stdout + run.stderr)
                match = re.search(r"^ZEROCOPY (\{[^\n]+\})", run.stdout, re.M)
                if not match or run.returncode:
                    raise RuntimeError(run.stdout[-7500:] + run.stderr[-3000:])
                row = json.loads(match[1])
                assert row["pair"] == pair and row["policy"] == policy and len(row["records"]) == COUNT
                summary["runs"].append(row)
                dio.save(a.output, summary)
                disk.unlink()
    assert len(summary["runs"]) == 2 * a.pairs
    assert len({r["lock_sha256"] for r in summary["runs"]}) == 1
    assert len({r["commit"] for r in summary["runs"]}) == 1
    assert len({first["artifact"]["sha256"] for r in summary["runs"] for first in r["records"]}) == 1
    summary["state"] = "COMPLETE"
    dio.save(a.output, summary)


if __name__ == "__main__":
    if GUEST:
        try:
            guest()
        except Exception:
            traceback.print_exc()
        finally:
            base.LIB.reboot(0x4321fedc)
    else:
        host()
