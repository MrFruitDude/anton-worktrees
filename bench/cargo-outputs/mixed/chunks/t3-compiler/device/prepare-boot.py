"""Build an unprivileged ext4 boot image for the compiler VM on x86-64 Arch Linux."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))
from device_io import create_disk, stage_binary


def stage(root):
    for name in ("dev", "proc", "sys", "tmp", "fixture", "bench", "usr/bin"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "bin").symlink_to("usr/bin")
    (root / "lib").symlink_to("usr/lib")
    (root / "usr/bin/cc").symlink_to("gcc")
    for tool in ("sh", "gcc", "as", "ld", "ar"):
        stage_binary(root, shutil.which(tool), f"/usr/bin/{tool}")
    gcc = Path(subprocess.check_output(["gcc", "-print-libgcc-file-name"], text=True).strip()).parent
    shutil.copytree(gcc, root / gcc.relative_to("/"), symlinks=True)
    for file in ("collect2", "lto-wrapper"):
        stage_binary(root, str(gcc / file))
    for pattern in ("*crt*.o", "libc.so*", "libc_nonshared.a", "ld-linux-x86-64.so.2", "libm.so*", "libmvec.so*",
                    "libdl.*", "librt.*", "libpthread.*", "libutil.*", "libgcc_s.so*",
                    "libresolv*", "libz.so*"):
        for path in Path("/usr/lib").glob(pattern):
            if path.is_file():
                shutil.copy2(path, root / "usr/lib" / path.name)

    stage_binary(root, sys.executable, "/usr/bin/python3")
    stdlib = Path(sysconfig.get_path("stdlib"))
    skipped = {"site-packages", "__pycache__", "test", "tests", "idlelib", "ensurepip"}
    for path in stdlib.rglob("*"):
        if skipped.intersection(path.relative_to(stdlib).parts):
            continue
        if path.suffix == ".so":
            stage_binary(root, str(path))
        elif path.suffix == ".py":
            destination = root / path.relative_to("/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
    (root / "tmp").chmod(0o1777)
    init = root / "init"
    init.write_text("#!/bin/sh\nexec /bin/sh\n")
    init.chmod(0o755)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="compiler-boot-", dir=args.scratch) as temporary:
        root = Path(temporary)
        stage(root)
        create_disk(args.output, 1 << 30, "mkfs.ext4", "-q", "-F", "-d", root)


if __name__ == "__main__":
    main()
