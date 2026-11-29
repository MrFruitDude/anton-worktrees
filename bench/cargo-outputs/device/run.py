"""Sample real Cargo artifacts read-only, then measure four networkless Btrfs guests."""
import argparse
from collections import defaultdict
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
BENCH = HERE.parents[1]
sys.path[:0] = [str(HERE.parent), str(BENCH / "queue-compression")]
from inventory import discover, key, open_record

BINARY_SHA = "42a66010524551a2ce94c8d42539b0f401ed73e692f7b5357a43c9edf07c5a54"
PROFILE = "debug"
GOAL = 32 << 20


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def sample(repo, destination):
    corpus, counts = discover(repo)
    by_name = defaultdict(dict)
    for identity, item in corpus.items():
        if item["links"] != 1 or not 65_536 <= item["size"] <= 4_194_304:
            continue
        for root, profile, name in item["relative_aliases"]:
            if profile == PROFILE:
                by_name[name, item["size"]][identity] = root
    files = []
    logical_bytes = 0
    candidate_order = sorted(by_name, key=lambda pair: (hashlib.sha256(os.fsencode(pair[0])).digest(), pair[1]))
    names = set()
    for name, size in candidate_order:
        if name in names:
            continue
        members = by_name[name, size]
        if len(set(members.values())) < 2:
            continue
        matches = defaultdict(list)
        for identity in sorted(members):
            row = corpus[identity]
            with open_record(row) as reader:
                digest = hashlib.file_digest(reader, "sha256").hexdigest()
                assert key(os.fstat(reader.fileno())) == row["token"]
            matches[digest].append(identity)
        checksum, identities = max(matches.items(), key=lambda row: (len(row[1]), row[0]))
        roots = {members[i] for i in identities}
        if len(roots) < 2:
            continue
        row = corpus[min(identities)]
        artifact = destination / name
        with open_record(row) as source, artifact.open("xb") as output:
            mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode)
            shutil.copyfileobj(source, output)
            assert key(os.fstat(source.fileno())) == row["token"]
        assert sha(artifact) == checksum
        names.add(name)
        files.append(dict(name=name, size=size, sha256=checksum, mode=mode,
                          observed_equal_inodes=len(identities), observed_equal_roots=len(roots)))
        logical_bytes += size
        if logical_bytes >= GOAL:
            break
    assert GOAL <= logical_bytes <= GOAL + (4 << 20)
    assert set(Path(row["name"]).suffix for row in files) == {".rlib", ".rmeta"}
    return dict(profile=PROFILE, logical_bytes_per_tree=logical_bytes, file_count=len(files),
                host_inventory=counts, selected=files)


def cargo_fixture(root):
    """Stage the Rust/Cargo reader on the boot disk and generate two control artifacts."""
    cargo, rustc = [subprocess.check_output(["rustup", "which", name], text=True).strip()
                    for name in ("cargo", "rustc")]
    sysroot = Path(subprocess.check_output([rustc, "--print", "sysroot"], text=True).strip()).resolve(strict=True)
    for program in (cargo, rustc):
        program = Path(program).resolve(strict=True)
        queue.dio.stage_binary(root, str(program))
    shutil.copytree(sysroot / "lib", root / sysroot.relative_to("/") / "lib", dirs_exist_ok=True)
    (root / "toolchain").symlink_to(sysroot)
    source = root / "device_fixture.rs"
    generator = random.Random(42)
    source.write_text("pub fn answer() -> u32 { 42 }\n" + "".join(
        f"pub const PROBE_{generator.getrandbits(96):024X}: u64 = {generator.getrandbits(64)};\n"
        for _ in range(512)
    ))
    subprocess.run([rustc, "--crate-name=device_fixture", "--crate-type=rlib", "--emit=link,metadata",
                    "-C", "debuginfo=2", f"--remap-path-prefix={root}=/bootstrap",
                    source, "--out-dir", root / "artifacts"], check=True)
    source.unlink()
    consumer = root / "consumer"
    (consumer / "src").mkdir(parents=True)
    (consumer / "Cargo.toml").write_text('[package]\nname="device_consumer"\nversion="0.1.0"\nedition="2024"\n')
    (consumer / "src/lib.rs").write_text('pub fn read_fixture() -> u32 { device_fixture::answer() }\n')
    rows = []
    for ext in ("rlib", "rmeta"):
        path = root / "artifacts" / f"libdevice_fixture.{ext}"
        size = path.stat().st_size
        assert 65_536 <= size <= 4_194_304
        rows.append(dict(name=path.name, size=size, sha256=sha(path), mode=0o644))
    return rows


def vm(args):
    assert sha(args.binary) == BINARY_SHA
    args.output.mkdir(parents=True, exist_ok=True)
    assert not (args.output / "results.json").exists()
    with tempfile.TemporaryDirectory(prefix="cargo-device-", dir=args.scratch) as folder:
        private = Path(folder)
        root = private / "root"
        queue.stage(root)
        for name in ("git", "ar"):
            queue.dio.stage_binary(root, shutil.which(name), f"/usr/bin/{name}")
        queue.dio.stage_binary(root, str(args.binary), "/usr/bin/anton-worktrees")
        for path in (HERE / "guest.py", HERE.parent / "inventory.py"):
            shutil.copy2(path, root / "bench" / path.name)
        (root / "artifacts").mkdir()
        selection = sample(args.repo, root / "artifacts")
        reader = cargo_fixture(root)
        (root / "fixture-spec.json").write_text(json.dumps(dict(corpus=selection["selected"], reader=reader)))
        (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/guest.py\n")
        boot = private / "boot.ext4"
        queue.dio.create_disk(boot, 2 << 30, "mkfs.ext4", "-q", "-F", "-d", root)
        shutil.rmtree(root)
        records = dict(status="RUNNING", binary_sha256=BINARY_SHA, kernel_sha256=sha(args.kernel),
                       runner_sha256=sha(Path(__file__)), guest_sha256=sha(HERE / "guest.py"),
                       compression="compress=zstd:3", format="data single, metadata DUP",
                       sample=selection, cargo_read_controls=reader, runs=[])

        run_samples(args, private, boot, records)


def run_samples(args, private, boot, records):
    def checkpoint():
        pending = args.output / "results.tmp"
        pending.write_text(json.dumps(records, indent=2) + "\n")
        pending.replace(args.output / "results.json")

    checkpoint()
    order = ("stock", "cargo", "cargo", "stock")
    for position, arm in enumerate(order, 1):
        if position <= len(records["runs"]):
            continue
        print(f"Starting guest {position} ({arm})", flush=True)
        disk = private / "sample.btrfs"
        disk.unlink(missing_ok=True)
        queue.dio.create_disk(disk, 768 << 20, "mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup")
        cmd = [args.qemu, "-L", args.bios_dir, "-enable-kvm", "-cpu", "host", "-m", "1536", "-smp", "2",
               "-display", "none", "-nodefaults", "-nic", "none", "-serial", "stdio", "-no-reboot",
               "-kernel", args.kernel, "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
               "-drive", f"file={disk},format=raw,if=virtio,cache=none",
               "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 arm={arm} sample={position}"]
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=300)
        line = re.search(r"^RESULT (\{[^\n]+\})", proc.stdout, re.M)
        if proc.returncode or line is None:
            raise RuntimeError((proc.stdout + proc.stderr)[-6000:])
        row = json.loads(line[1])
        assert row["arm"] == arm and row["sample"] == position and row["verified"]
        if records["runs"]:
            assert row["manifest_sha256"] == records["runs"][0]["manifest_sha256"]
        records["runs"].append(row)
        checkpoint()
        disk.unlink()
    records["status"] = "COMPLETE"
    checkpoint()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "binary", "qemu", "bios-dir", "kernel", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--resume", type=Path, help="Private disk directory from an interrupted run")
    options = parser.parse_args()
    for name in ("repo", "binary", "qemu", "bios_dir", "kernel", "scratch"):
        setattr(options, name, getattr(options, name).resolve(strict=True))
    spec = importlib.util.spec_from_file_location("queue_stage", BENCH / "queue-compression" / "run.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    if options.resume is None:
        vm(options)
    else:
        private = options.resume.resolve(strict=True)
        records = json.loads((options.output / "results.json").read_text())
        assert private.parent == options.scratch and private.name.startswith("cargo-device-")
        assert records["status"] == "RUNNING" and records["runs"]
        assert sha(options.binary) == records["binary_sha256"] == BINARY_SHA
        assert sha(options.kernel) == records["kernel_sha256"]
        assert sha(HERE / "guest.py") == records["guest_sha256"]
        boot = private / "boot.ext4"
        records["resumed_runner_sha256"] = sha(Path(__file__))
        records["resumed_after_sample"] = len(records["runs"])
        records["resumed_boot_disk_sha256"] = sha(boot)
        run_samples(options, private, boot, records)
