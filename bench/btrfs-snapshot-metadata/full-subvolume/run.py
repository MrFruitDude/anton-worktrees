"""Run fresh KVM guests comparing stock linked worktrees with whole-subvolume snapshots.

Host mode starts one container per arm (QEMU, Btrfs tools and Git come from the image) and passes
/dev/kvm through. Container mode stages a minimal guest root, creates a private 4 GiB Btrfs device
(single data, duplicated metadata) and boots the pinned kernel without networking.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile

HERE = Path(__file__).resolve().parent
BUNDLE = "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
KERNEL = "0dbd22808a9870df7ca5ccda3a8bb4aacc74cde247fa688d975a46c48b2d29c0"
IMAGE = "anton-qemu:trixie"
MATRICES = {
    "layouts": (("stock", "main-subvolume", "seed-snapshot"), ("seed-snapshot", "main-subvolume", "stock")),
    "noatime": (("stock", "main-subvolume", "main-subvolume-noatime"),
                ("main-subvolume-noatime", "main-subvolume", "stock")),
    "refresh": (("stock", "main-subvolume-noatime"), ("main-subvolume-noatime", "stock")),
}
ORDERS = MATRICES["layouts"]


def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def stage_binary(root, source, destination=None):
    target = root / Path(destination or source).relative_to("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    for dep in re.findall(r"(?:=>\s+|^\s*)(/\S+)", subprocess.check_output(["ldd", source], text=True), re.M):
        lib = root / Path(dep).relative_to("/")
        if not lib.exists():
            lib.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dep, lib)


def container(arm, output):
    with tempfile.TemporaryDirectory(dir="/work") as tmp:
        tmp = Path(tmp)
        root = tmp / "root"
        for sub in ("proc", "sys", "dev", "tmp", "fixture", "bench", "bin", "usr/bin"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        stage_binary(root, sys.executable, "/usr/bin/python3")
        for tool in ("git", "btrfs"):
            stage_binary(root, shutil.which(tool), "/usr/bin/" + tool)
        stage_binary(root, shutil.which("sh"), "/bin/sh")
        lib = Path(sysconfig.get_path("stdlib"))
        for path in lib.rglob("*"):
            parts = set(path.relative_to(lib).parts)
            if parts & {"site-packages", "dist-packages", "__pycache__", "test", "tests", "idlelib", "ensurepip"}:
                continue
            if path.suffix == ".so":
                stage_binary(root, str(path))
            elif path.suffix == ".py":
                dst = root / path.relative_to("/")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dst)
        shutil.copy2("/bench/guest.py", root / "bench/guest.py")
        shutil.copy2("/input/fixture.bundle", root / "fixture.bundle")
        init = root / "init"
        init.write_text("#!/bin/sh\nexec /usr/bin/python3 -B /bench/guest.py\n")
        init.chmod(0o755)
        boot, disk = tmp / "boot.ext4", tmp / "test.btrfs"
        for path, size in ((boot, 1 << 30), (disk, 4 << 30)):
            with path.open("xb") as f:
                f.truncate(size)
        subprocess.run(["mkfs.ext4", "-q", "-F", "-d", root, boot], check=True)
        subprocess.run(["mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup", disk], check=True)
        cmd = ["qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-m", "3072", "-smp", "2",
               "-display", "none", "-nodefaults", "-nic", "none", "-serial", "stdio", "-no-reboot",
               "-kernel", "/input/vmlinuz", "-drive", f"file={boot},format=raw,if=virtio,snapshot=on",
               "-drive", f"file={disk},format=raw,if=virtio,cache=none",
               "-append", f"root=/dev/vda rw init=/init console=ttyS0 quiet panic=1 anton_arm={arm}"]
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=1500)
        Path(output).with_suffix(".log").write_text(proc.stdout + proc.stderr)
        line = re.search(r"^RESULT (\{[^\n]+\})", proc.stdout, re.M)
        if not line:
            raise SystemExit(f"guest failed for {arm}; see log")
        row = json.loads(line[1])
        row["qemu"] = subprocess.check_output(["qemu-system-x86_64", "--version"], text=True).splitlines()[0]
        Path(output).write_text(json.dumps(row, indent=2) + "\n")


def host(args):
    global ORDERS
    ORDERS = MATRICES[args.matrix]
    assert sha(args.bundle) == BUNDLE and sha(args.kernel) == KERNEL
    inputs = {"guest_sha256": sha(HERE / "guest.py"), "runner_sha256": sha(__file__)}
    args.output.mkdir(parents=True, exist_ok=args.resume)
    for block, order in enumerate(ORDERS, 1):
        for arm in order:
            out = args.output / f"{block}-{arm}.json"
            if out.exists():
                continue
            print(f"block {block}: {arm}", flush=True)
            subprocess.run(["docker", "run", "--rm", "--device", "/dev/kvm", "--network", "none",
                            "-u", f"{os.getuid()}:{os.getgid()}", "--group-add", str(os.stat('/dev/kvm').st_gid),
                            "-v", f"{HERE}:/bench:ro", "-v", f"{args.bundle}:/input/fixture.bundle:ro",
                            "-v", f"{args.kernel}:/input/vmlinuz:ro", "-v", f"{args.output}:/out",
                            "-v", f"{args.scratch}:/work", IMAGE,
                            "python3", "-B", "/bench/run.py", "--container", arm, f"/out/{out.name}"], check=True)
    runs = [json.loads((args.output / f"{b}-{a}.json").read_text())
            for b, order in enumerate(ORDERS, 1) for a in order]
    assert inputs == {"guest_sha256": sha(HERE / "guest.py"), "runner_sha256": sha(__file__)}, "inputs changed"
    summary = {"bundle_sha256": BUNDLE, "kernel_sha256": KERNEL, **inputs, "orders": ORDERS, "runs": runs}
    (args.output / "results.json").write_text(json.dumps(summary, indent=2) + "\n")
    labels = [(b, a) for b, order in enumerate(ORDERS, 1) for a in order]
    for (b, a), r in zip(labels, runs, strict=True):
        print(b, a, round(r["over_empty"]["total"] / 1e6, 2), "MB")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--container"]:
        container(sys.argv[2], sys.argv[3])
    else:
        p = argparse.ArgumentParser(description=__doc__)
        for name in ("bundle", "kernel", "scratch", "output"):
            p.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=True)
        p.add_argument("--resume", action="store_true")
        p.add_argument("--matrix", choices=sorted(MATRICES), default="layouts")
        host(p.parse_args())
