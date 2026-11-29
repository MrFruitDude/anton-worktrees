"""Qualify a locked source install using only the five installed kit binaries."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PACKAGE = REPO / "crates/anton-checkpoint-tools"
CHUNKS = REPO / "bench/cargo-outputs/mixed/chunks"
ENTRY_POINTS = {
    "anton-checkpoint", "anton-checkpoint-mount", "anton-pin",
    "anton-working-set-study", "anton-read-session",
}


def invoke(*args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, timeout=300, **kwargs)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout.strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install(root):
    install_root = root / "install"
    manifest = tomllib.loads((PACKAGE / "Cargo.toml").read_text())
    package = manifest["package"]
    expected = f"{package['name']} {package['version']}"
    assert {item["name"] for item in manifest["bin"]} == ENTRY_POINTS
    build_env = os.environ | {"CARGO_TARGET_DIR": str(root / "kit-target"), "TMPDIR": str(root / "tmp")}
    invoke("cargo", "install", "--locked", "--offline", "--path", PACKAGE,
           "--root", install_root, env=build_env)
    receipt = json.loads((install_root / ".crates2.json").read_text())["installs"]
    assert len(receipt) == 1
    name, install_metadata = next(iter(receipt.items()))
    assert name.startswith(expected + " (") and set(install_metadata["bins"]) == ENTRY_POINTS
    installed = install_root / "bin"
    assert {path.name for path in installed.iterdir()} == ENTRY_POINTS
    report = dict(package=package["name"], version=package["version"],
                  cargo=invoke("cargo", "--version"), rustc=invoke("rustc", "--version"),
                  manifest_sha256=digest(PACKAGE / "Cargo.toml"), lockfile_sha256=digest(PACKAGE / "Cargo.lock"),
                  cargo_receipt=f"{expected} (path source)",
                  binaries_sha256={name: digest(installed / name) for name in sorted(ENTRY_POINTS)})
    return installed, report


def demo_links(root, installed, base_packer):
    links = root / "demo-bin"
    links.mkdir()
    if base_packer is None:
        packer_src = root / "two-hop"
        target = root / "packer-target"
        invoke("sh", CHUNKS / "two-hop/prepare.sh", packer_src)
        invoke("cargo", "build", "--locked", "--offline", "--release",
               "--manifest-path", packer_src / "Cargo.toml",
               env=os.environ | {"CARGO_TARGET_DIR": str(target), "TMPDIR": str(root / "tmp")})
        base_packer = target / "release/anton-chunk-study"
    (links / "pack-base").symlink_to(base_packer)
    for alias, name in (("checkpoint", "anton-checkpoint"), ("mount-checkpoint", "anton-checkpoint-mount"),
                        ("working-set", "anton-working-set-study")):
        (links / alias).symlink_to(installed / name)
    return links


def fallback(root, installed):
    native = root / "tree-00"
    projection = native / "target"
    projection.mkdir(parents=True)
    profile = root / "native-profile"
    result = subprocess.run(
        [installed / "anton-read-session", profile, "package-fallback", projection, "--", sys.executable,
         "-c", "import json, os, sys; print(json.dumps([os.getcwd(), sys.argv[1:]])); raise SystemExit(37)",
         "one argument", "$(literal)", "--flag"],
        cwd=native, capture_output=True, text=True, timeout=30,
        env=os.environ | {"ANTON_READ_SESSION_TRACE": "1"})
    assert result.returncode == 37 and not profile.exists()
    assert json.loads(result.stdout) == [str(native), ["one argument", "$(literal)", "--flag"]]
    traces = events(result.stderr)
    assert "projection is not a read-only FUSE filesystem" in traces["cache-bypassed"]["detail"]
    return dict(exit_code=result.returncode, argv_and_cwd_preserved=True, profile_created=False,
                cache_bypass=traces["cache-bypassed"]["detail"])


def events(stderr):
    return {row["event"]: row for row in (
        json.loads(line.removeprefix("anton-read-session "))
        for line in stderr.splitlines() if line.startswith("anton-read-session {"))}


def offline_fixture(runtime, installed):
    archive = runtime / "base.anton"
    checkpoint = installed / "anton-checkpoint"
    result = json.loads(invoke(checkpoint, "verify-base", archive))
    assert result["files_verified"] == 7 and result["archive_sha256"] == digest(archive)
    return result


def read_sessions(root, installed, demo):
    runtime = root / "runtime"
    archive, checkpoint, metadata = (runtime / p for p in ("base.anton", "checkpoint-with-metadata", "base-metadata"))
    lower = runtime / "lower"
    projection = lower / "tree-01/target"
    store = runtime / "worktrees"
    trees = [store / f"tree-{i:02}" for i in range(2)]
    compare = demo["compare"]
    library = demo["LIBRARY"]
    output = runtime / "consumer"
    generation = hashlib.sha256("".join(digest(p) for p in (archive, checkpoint, metadata)).encode()).hexdigest()
    cache = runtime / "profile-cache"
    compiler = runtime / "compiler"
    expected_output = (compiler / "expected").read_text()
    records = []
    modes = (("miss", "profile-published"), ("hit", "profile-warmed"))
    for phase, required in modes:
        socket = runtime / f"{phase}.sock"
        with demo["mount_lower"](compare, installed / "anton-checkpoint-mount",
                                  archive, checkpoint, lower, socket,
                                  extra_args=("--base-metadata", metadata)):
            with compare.connect(store / "layers", trees, lower):
                command = [installed / "anton-read-session", cache, generation, projection, "--",
                           "rustc", "--edition=2021", compiler / "consumer.rs", "--extern",
                           f"anton_demo={library}", "-o", output]
                result = subprocess.run(command, cwd=trees[1], capture_output=True, text=True,
                                        check=True, timeout=60, env=os.environ | {"ANTON_READ_SESSION_TRACE": "1"})
                trace = events(result.stderr)
                assert required in trace, result.stderr
                assert invoke(output) == expected_output
                records.append(dict(phase=phase, events=list(trace), executable_sha256=digest(output),
                                    fuse=demo["telemetry"](socket)))
                output.unlink()
    assert records[0]["executable_sha256"] == records[1]["executable_sha256"]
    profile_files = list(cache.glob("*.json"))
    assert len(profile_files) == 1
    assert all(record["fuse"]["decode_errors"] == 0 for record in records)
    return dict(adjacent_helper_used=True, checks=records, profile_bytes=profile_files[0].stat().st_size)


def pin_fixture(root, installed, demo):
    runtime = root / "runtime"
    lower = runtime / "lower"
    archive, side, metadata = (runtime / name for name in ("base.anton", "checkpoint-with-metadata", "base-metadata"))
    compare, library = demo["compare"], demo["LIBRARY"]
    groups = json.loads((runtime / "inventory.json").read_text())["groups"]
    rows = []
    for ordinal, group in enumerate(groups):
        source = Path(group["root"]) / library
        info = source.stat()
        mtime_seconds, mtime_nanoseconds = divmod(info.st_mtime_ns, 1_000_000_000)
        attributes = dict(mode=stat.S_IMODE(info.st_mode), uid=info.st_uid, gid=info.st_gid,
                          mtime_seconds=mtime_seconds, mtime_nanoseconds=mtime_nanoseconds)
        expected = group["files"][str(library)]
        rows.append(dict(path=f"tree-{ordinal:02}/{library}", size=expected["bytes"],
                         sha256=expected["sha256"], metadata=attributes))
    assert len(rows) == 2 and rows[0]["sha256"] == rows[1]["sha256"]
    manifest = runtime / "pins.json"
    manifest.write_text(json.dumps(dict(files=rows)) + "\n")
    destination = root / "pin-layers"
    socket = runtime / "pin.sock"
    views = root / "pin-views"
    views.mkdir()
    trees = compare.make_trees(views, groups)
    with demo["mount_lower"](compare, installed / "anton-checkpoint-mount", archive, side, lower, socket,
                              extra_args=("--base-metadata", metadata)):
        report = json.loads(invoke(installed / "anton-pin", lower, manifest, destination))
        assert report["trees"] == 2
        assert [item["sha256"] for item in report["files"]] == [item["sha256"] for item in rows]
        assert report["manifest_sha256"] == digest(manifest)
        with compare.connect(destination, trees, lower):
            for ordinal, item in enumerate(rows):
                merged = trees[ordinal] / library
                assert digest(merged) == item["sha256"]
                assert merged.stat().st_size == item["size"]
                assert not os.listxattr(merged)
        assert not any(os.path.ismount(tree / "target") for tree in trees)
    assert not os.path.ismount(lower)
    return report


def mounted_fixture(root, parent_namespace):
    assert os.readlink("/proc/self/ns/mnt") != parent_namespace
    runtime, links = root / "runtime", root / "demo-bin"
    demo_file = CHUNKS / "demo/demo.py"
    log = invoke(sys.executable, "-B", demo_file, runtime, links, parent_namespace)
    passed = [line for line in log.splitlines() if line.startswith("PASS:")]
    assert len(passed) == 3, log
    demo = runpy.run_path(str(demo_file))
    installed = root / "install/bin"
    report = dict(state="complete", demo_checks=passed, read_session=read_sessions(root, installed, demo),
                  pin=pin_fixture(root, installed, demo), mounts_closed=True)
    print(json.dumps(report))


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        mounted_fixture(Path(sys.argv[2]), sys.argv[3])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--base-packer", type=lambda path: Path(path).resolve())
    parser.add_argument("--output", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    assert not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="kit-", dir=args.scratch) as temporary:
        root = Path(temporary)
        (root / "tmp").mkdir()
        installed, report = install(root)
        report["native_fallback"] = fallback(root, installed)
        links = demo_links(root, installed, args.base_packer)
        demo_file = CHUNKS / "demo/demo.py"
        runtime = root / "runtime"
        runtime.mkdir()
        env = os.environ | {"TMPDIR": str(root / "tmp")}
        invoke(sys.executable, "-B", demo_file, "--prepare", runtime, links, env=env)
        report["offline"] = offline_fixture(runtime, installed)
        report["base_packer_sha256"] = digest(links / "pack-base")
        kernel = subprocess.run(("unshare", "-Urnm", "--propagation", "private", "--", "true"),
                                capture_output=True, timeout=10)
        if Path("/dev/fuse").is_char_device() and kernel.returncode == 0:
            parent = os.readlink("/proc/self/ns/mnt")
            report["mounted"] = json.loads(invoke("unshare", "-Urnm", "--propagation", "private", "--",
                                                  sys.executable, "-B", __file__, "--child", root, parent,
                                                  env=env))
        else:
            missing = "/dev/fuse unavailable" if not Path("/dev/fuse").is_char_device() else "namespaces unavailable"
            report["mounted"] = dict(state="not_run", reason=missing)
    report.update(scratch_removed=not root.exists(), kernel=os.uname().release,
                  verifier_sha256=digest(Path(__file__)))
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
