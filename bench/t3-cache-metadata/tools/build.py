"""Build isolated diagnostic copies of T3 nightly .5413 on Apple Silicon."""

import argparse
import hashlib
from pathlib import Path
import platform
import shlex
import shutil
import struct
import subprocess

import patch
import patch_bulk
import patch_cpu
import patch_direct
import patch_meta
import patch_restore
import patch_retained

HERE = Path(__file__).resolve().parent
STUDY = HERE.parent
BENCH = STUDY.parent
ASSET = "25d5ca4cd3dd4c88e9c0c2e5f067b1307d77c52af6a97eee7d7526d949f9e1b5"
ARMS = "control overlap bulk both checked native memo packed direct guarded retained".split()


def source(package):
    binary = (package / "t3").read_bytes()
    expected = "d87544dd9f34ec6337c74e01a684a2dd97de10f75b37e9d8f8d4d7aca5c2a1fe"
    if hashlib.sha256(binary).hexdigest() != expected:
        raise ValueError("expected the published .5413 Apple Silicon executable")
    token = b"binMain.mjs"
    at = 0
    while True:
        found = binary.index(token, at)
        at = found + len(token)
        length = struct.unpack_from("<Q", binary, at)[0]
        if (
            binary.startswith(b"#!/usr/bin/env node", at + 8)
            and 1_000_000 < length < 100_000_000
        ):
            text = binary[at + 8 : at + 8 + length]
            if hashlib.sha256(text).hexdigest() != ASSET:
                raise ValueError("unexpected JavaScript asset")
            return text.decode()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("package", "scratch", "node"):
        p.add_argument("--" + name, type=Path, required=True)
    a = p.parse_args()
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        p.error("this APFS experiment requires Apple Silicon")
    package, root, node = (
        a.package.resolve(strict=True),
        a.scratch.resolve(),
        a.node.resolve(strict=True),
    )
    base = source(package)
    root.mkdir(mode=0o700, exist_ok=False)
    (root / "profiles").mkdir()

    def run(*cmd):
        subprocess.run(cmd, check=True)

    target = root / "target"
    run(
        "cargo",
        "build",
        "--locked",
        "--release",
        "--manifest-path",
        STUDY / "bulk/Cargo.toml",
        "--target-dir",
        target,
    )
    library = target / "release/libanton_index_metadata.dylib"
    stage = root / "stage"
    run("rustc", "--edition=2021", "-O", HERE / "stage.rs", "-o", stage)
    shutil.copyfile(HERE / "write.rs", root / "write.rs")
    shutil.copyfile(
        BENCH / "apfs-compression/pack/t3/resource_fork.rs", root / "resource_fork.rs"
    )
    writer = root / "direct.dylib"
    run(
        "rustc",
        "--edition=2021",
        "--crate-type",
        "cdylib",
        "-O",
        root / "write.rs",
        "-o",
        writer,
    )
    base_harness = BENCH / "t3_builtin_cache.py"
    if hashlib.sha256(base_harness.read_bytes()).hexdigest() != "aeea0363f48b928f13d27d7afe43067e75bb103cf4ae8cde85d9e9ce7dc63c36":
        raise ValueError("the measurement patch needs the pinned base harness")
    run(
        "patch",
        "-s",
        "-o",
        root / "measured.py",
        BENCH / "t3_builtin_cache.py",
        HERE / "measured.patch",
    )
    shutil.copyfile(
        BENCH / "apfs-native-source-sharing/edit-detection/probe.py",
        root / "edit_base.py",
    )
    for arm in ARMS:
        out = root / arm
        out.mkdir()
        for name in ("node_modules", "client", "resource-monitor"):
            (out / name).symlink_to(
                (package / name).resolve(strict=True), target_is_directory=True
            )
        entry = out / "entry.mjs"
        entry.write_text(
            'import {runCliCommand} from "./binMain.mjs"; await runCliCommand();\n'
        )
        wrapper = out / "t3"
        wrapper.write_text(
            "#!/bin/sh\nexec "
            + shlex.quote(str(node))
            + " "
            + shlex.quote(str(entry))
            + ' "$@"\n'
        )
        wrapper.chmod(0o755)
        modified = patch.transform(
            base, stage if arm in ("overlap", "both") else None, root / (arm + ".log")
        )
        if arm not in ("control", "native", "overlap"):
            modified = patch_bulk.patch(modified, library, arm == "checked")
        if arm in ("memo", "packed", "direct", "guarded", "retained"):
            modified = patch_restore.transform(
                modified, guard=arm in ("guarded", "retained"), memo=True
            )
        if arm == "packed":
            modified = patch.once(modified, patch_meta.NEEDLE, patch_meta.REPLACEMENT)
        if arm in ("direct", "retained"):
            modified = patch_direct.transform(modified, writer)
        if arm == "retained":
            modified = patch_retained.transform(modified)
        if arm in ("native", "memo", "packed", "direct", "guarded", "retained"):
            modified = patch_cpu.transform(modified)
        final = out / "binMain.mjs"
        final.write_text(modified)
        run(node, "--check", final)


if __name__ == "__main__":
    main()
