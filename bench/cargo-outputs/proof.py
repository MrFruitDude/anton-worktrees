#!/usr/bin/env python3
"""Exercise equal, different and shared files plus ordinary Cargo readers on Btrfs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import shutil
import subprocess
import time

from inventory import key, mapping


def command(*args, **kwargs):
    return subprocess.check_output(args, text=True, timeout=90, **kwargs).strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy_independent(source, destination):
    with source.open("rb") as src, destination.open("xb") as dest:
        shutil.copyfileobj(src, dest)


def physical(path):
    with path.open("rb") as stream:
        os.fsync(stream.fileno())
    st = path.stat()
    result = mapping(dict(path=path, size=st.st_size, token=key(st)))
    assert result is not None
    return result[0]


def meter():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.perf_counter(), usage.ru_utime + usage.ru_stime, usage.ru_inblock, usage.ru_oublock


def run(root, supplied):
    assert command("findmnt", "-T", root, "-no", "FSTYPE") == "btrfs"
    (root / ".disposable-proof").touch(exist_ok=False)
    binary = root / "probe"
    command("rustc", "-O", Path(__file__).with_name("probe.rs"), "-o", binary)

    def probe(a, b):
        before = meter()
        result = json.loads(command(binary, root, a, b))
        elapsed, cpu, reads, writes = (b-a for a, b in zip(before, meter()))
        result.update(wall_seconds=elapsed, child_cpu_seconds=cpu, child_input_blocks=reads, child_output_blocks=writes)
        return result

    def equal(a, b):
        assert a.stat().st_ino != b.stat().st_ino
        assert physical(a) != physical(b)
        expected = digest(a)
        assert expected == digest(b)
        result = probe(a, b)
        assert result["status"] == 0 and result["accepted_bytes"] == a.stat().st_size
        assert physical(a) == physical(b)
        assert digest(a) == digest(b) == expected
        return dict(result, sha256=expected, shared_extent_map=True)

    a, b = (root / name for name in ("a.rlib", "b.rlib"))
    for name in (a.name, b.name):
        copy_independent(supplied / name, root / name)
    baseline = equal(a, b)
    altered = root / "different.rlib"
    copy_independent(a, altered)
    with altered.open("r+b") as stream:
        char = stream.read(1)
        stream.seek(0)
        stream.write(bytes((char[0] ^ 1,)))
    map_before, checksum_before = physical(altered), digest(altered)
    result = probe(a, altered)
    assert result["status"] == 1 and result["accepted_bytes"] == 0
    assert physical(altered) == map_before and digest(altered) == checksum_before
    different = dict(result, unchanged=True)

    existing = root / "existing.rlib"
    command("cp", "--reflink=always", a, existing)
    assert physical(existing) == physical(a)
    result = probe(a, existing)
    assert result["status"] == 0 and digest(existing) == digest(a)
    assert physical(existing) == physical(a)
    already = dict(result, already_shared=True, reported_bytes_are_new_savings=False)

    alias = root / "alias.rlib"
    os.link(b, alias)
    hardlink = probe(b, alias)
    assert hardlink["same_inode"] and not hardlink["attempted"]
    protected = digest(a)
    with b.open("r+b") as stream:
        char = stream.read(1)
        stream.seek(0)
        stream.write(bytes((char[0] ^ 1,)))
    assert digest(a) == digest(existing) == protected
    assert digest(b) == digest(alias) != protected
    assert physical(a) != physical(b)

    source = root / "workspace"
    for path in ("dep/src", "app/src"):
        (source / path).mkdir(parents=True)
    (source / "Cargo.toml").write_text('[workspace]\nmembers = ["app", "dep"]\nresolver = "3"\n')
    (source / "dep/Cargo.toml").write_text('[package]\nname = "fixture_dep"\nversion = "0.1.0"\nedition = "2024"\n')
    (source / "app/Cargo.toml").write_text(
        '[package]\nname = "fixture_app"\nversion = "0.1.0"\nedition = "2024"\n'
        '[dependencies]\nfixture_dep = { path = "../dep" }\n'
    )
    generator = random.Random(42)
    exported = "".join(
        f"pub const PROBE_{generator.getrandbits(96):024X}: u64 = {generator.getrandbits(64)};\n"
        for _ in range(512)
    )
    (source / "dep/src/lib.rs").write_text("pub fn answer() -> u32 { 42 }\n" + exported)
    (source / "app/src/main.rs").write_text(
        'fn main() { println!("{}", fixture_dep::answer()); }\n'
        '#[test] fn from_linked_library() { assert_eq!(fixture_dep::answer(), 42); }\n'
    )
    cargo = shutil.which("cargo")
    env = os.environ | {"CARGO_TARGET_DIR": str(source / "target"), "CARGO_NET_OFFLINE": "true"}
    command(cargo, "build", "--offline", "--quiet", "-p", "fixture_dep", cwd=source, env=env)
    cargo_results, cargo_artifacts = {}, {}
    for suffix in ("rlib", "rmeta"):
        path, = (source / "target/debug/deps").glob(f"libfixture_dep-*.{suffix}")
        donor = root / ("cargo-donor." + suffix)
        copy_independent(path, donor)
        cargo_results[suffix] = equal(donor, path)
        cargo_artifacts[suffix] = (donor, path, path.stat().st_ino)
    tests = command(cargo, "test", "--offline", "--quiet", "-p", "fixture_app", cwd=source, env=env)
    assert "1 passed" in tests
    command(cargo, "build", "--offline", "--quiet", "-p", "fixture_app", cwd=source, env=env)
    answer = command(source / "target/debug/fixture_app")
    assert answer == "42"
    for suffix, (donor, path, inode) in cargo_artifacts.items():
        assert path.stat().st_ino == inode
        assert digest(path) == cargo_results[suffix]["sha256"]
        assert physical(donor) == physical(path)
        cargo_results[suffix]["same_inode_and_shared_after_cargo"] = True
    return dict(
        filesystem="Btrfs", toolchain=command("rustc", "--version"),
        real_equal_artifact=baseline, different_artifact=different, preexisting_reflink=already,
        hardlink_alias=hardlink, edit_saved_only_to_destination_inode=True,
        native_cargo_artifacts=cargo_results, native_cargo_tests_passed=1,
        native_cargo_build_passed=True, linked_executable_output=answer,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("supplied", type=Path)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.root.resolve(strict=True), args.supplied.resolve(strict=True)), indent=2))
