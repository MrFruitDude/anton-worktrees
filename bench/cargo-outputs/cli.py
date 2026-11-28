#!/usr/bin/env python3
"""Exercise normal maintain with the experimental Cargo adapter and native Cargo consumers."""
import argparse
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile

from proof import command, copy_independent, digest, physical

PROFILES = ("debug", "release")


def fixture(root, env, cargo):
    repo, linked, different = (root / name for name in ("source", "linked", "different"))
    repo.mkdir()

    def git(*args):
        return command("/usr/bin/git", "-C", repo, *args, env=env)

    git("init", "-q", "--initial-branch=main")
    for path in ("app/src", "dep/src", "prime/src"):
        (repo / path).mkdir(parents=True)
    (repo / ".gitignore").write_text("/target/\n")
    (repo / "Cargo.toml").write_text('[workspace]\nmembers = ["app", "dep", "prime"]\nresolver = "3"\n')
    (repo / "dep/Cargo.toml").write_text('[package]\nname = "probe_dep"\nversion = "0.1.0"\nedition = "2024"\n')
    (repo / "app/Cargo.toml").write_text(
        '[package]\nname = "probe_app"\nversion = "0.1.0"\nedition = "2024"\n'
        '[dependencies]\nprobe_dep = { path = "../dep" }\n'
    )
    (repo / "prime/Cargo.toml").write_text(
        '[package]\nname = "probe_prime"\nversion = "0.1.0"\nedition = "2024"\n'
        '[dependencies]\nprobe_dep = { path = "../dep" }\n'
    )
    (repo / "prime/src/main.rs").write_text(
        'fn main() { assert_eq!(probe_dep::answer(), 42); }\n'
    )
    generator = random.Random(42)
    exported = "".join(
        f"pub const PROBE_{generator.getrandbits(96):024X}: u64 = {generator.getrandbits(64)};\n"
        for _ in range(512)
    )
    (repo / "dep/src/lib.rs").write_text("pub fn answer() -> u32 { 42 }\n" + exported)
    (repo / "app/src/main.rs").write_text(
        'fn main() { println!("{}", probe_dep::answer()); }\n'
        '#[test] fn linked_library() { assert_eq!(probe_dep::answer(), 42); }\n'
    )
    command(cargo, "generate-lockfile", "--offline", "--quiet", cwd=repo, env=env)
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")
    for worktree in (linked, different):
        git("worktree", "add", "-q", "--detach", worktree)
    return repo, linked, different


def trial(binary, root, build_package):
    assert command("findmnt", "-T", root, "-no", "FSTYPE") == "btrfs"
    assert command(binary, "--version") == "strata-worktrees 0.3.0-alpha.2"
    home = root / "home"
    home.mkdir()
    env = dict(HOME=str(home), PATH="/usr/bin:/bin", LANG="C", SHELL="/bin/sh",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               STRATA_HOME=str(root / "state"))
    cargo = command("rustup", "which", "cargo")
    rustc = command("rustup", "which", "rustc")
    repo, linked, different = fixture(root, env | {"RUSTC": rustc}, cargo)
    # Both compile commands receive identical flags. Remapping the fixture roots
    # keeps their absolute source paths from changing otherwise identical outputs.
    cargo_env = env | dict(RUSTC=rustc, CARGO_INCREMENTAL="0",
                           CARGO_ENCODED_RUSTFLAGS="\x1f".join(
                               f"--remap-path-prefix={worktree}=/fixture" for worktree in (repo, linked)
                           ))

    def cargo_command(worktree, profile, action, package):
        mode = ["--release"] if profile == "release" else []
        return command(cargo, action, "--offline", "--quiet", *mode, "-p", package, cwd=worktree, env=cargo_env)

    owned = {}
    for profile in PROFILES:
        for worktree in (repo, linked):
            cargo_command(worktree, profile, "build", build_package)
        for extension in ("rlib", "rmeta"):
            a, = (repo / "target" / profile / "deps").glob(f"libprobe_dep-*.{extension}")
            rel = a.relative_to(repo)
            b, c = (root / rel for root in (linked, different))
            assert a.read_bytes() == b.read_bytes()
            assert 65_536 <= a.stat().st_size <= 4 * 1024 * 1024
            assert a.stat().st_ino != b.stat().st_ino
            before_a, before_b = physical(a), physical(b)
            assert before_a != before_b
            c.parent.mkdir(exist_ok=True, parents=True)
            copy_independent(a, c)
            with c.open("r+b") as stream:
                byte = stream.read(1)
                stream.seek(0)
                stream.write(bytes((byte[0] ^ 1,)))
            owned[profile, extension] = dict(
                a=a, b=b, c=c, a_inode=a.stat().st_ino, b_inode=b.stat().st_ino,
                a_links=a.stat().st_nlink, b_links=b.stat().st_nlink,
                shared_checksum=digest(a), different_checksum=digest(c),
                before_a=before_a, before_b=before_b, before_c=physical(c),
            )

    command(binary, "register", repo, env=env)

    def maintain(enabled):
        call_env = env | ({"STRATA_CARGO_OUTPUTS": "1"} if enabled else {})
        results = []
        for _ in range(20):
            result = json.loads(command(binary, "maintain", env=call_env))
            results.append(result)
            if result["status"] == "idle":
                return results
        raise AssertionError("normal maintenance failed to reach idle")

    off = maintain(False)
    assert all("cargo_outputs" not in report for report in off)
    for row in owned.values():
        assert physical(row["a"]) == row["before_a"] and physical(row["b"]) == row["before_b"]
    on = maintain(True)
    assert all(set(report["cargo_outputs"]) == set(PROFILES) for report in on)
    checks = {profile: {} for profile in PROFILES}
    for (profile, extension), row in owned.items():
        a, b, c = (row[k] for k in ("a", "b", "c"))
        shared = physical(a) == physical(b)
        assert shared == (row["a_links"] == row["b_links"] == 1), (profile, extension, row["a_links"], row["b_links"], shared)
        assert digest(a) == digest(b) == row["shared_checksum"]
        assert digest(c) == row["different_checksum"] and physical(c) == row["before_c"]
        if not shared:
            assert physical(a) == row["before_a"] and physical(b) == row["before_b"]
        checks[profile][extension] = dict(
            logical_bytes=a.stat().st_size, identical_shared=shared,
            source_links=row["a_links"], linked_links=row["b_links"],
            divergent_retained=True, sha256=row["shared_checksum"],
        )
    for profile in PROFILES:
        expected = sum(row["logical_bytes"] for row in checks[profile].values() if row["identical_shared"])
        accepted = sum(report["cargo_outputs"][profile]["bytes_accepted"] for report in on)
        assert accepted == expected
    cargo_runs = {}
    for profile in PROFILES:
        for label, worktree in (("source", repo), ("linked", linked)):
            tests = cargo_command(worktree, profile, "test", "probe_app")
            assert "1 passed" in tests
            cargo_command(worktree, profile, "build", "probe_app")
            assert command(worktree / "target" / profile / "probe_app", env=env) == "42"
            assert not subprocess.check_output(
                ["/usr/bin/git", "-C", worktree, "status", "--porcelain"], env=env,
            )
            cargo_runs[f"{profile}_{label}"] = dict(tests_passed=1, build_passed=True, output="42")
    for (profile, extension), row in owned.items():
        a, b = (row[k] for k in ("a", "b"))
        assert a.stat().st_ino == row["a_inode"] and b.stat().st_ino == row["b_inode"]
        assert digest(a) == digest(b) == row["shared_checksum"]
        shared = physical(a) == physical(b)
        assert shared == checks[profile][extension]["identical_shared"]
        checks[profile][extension]["same_inodes_and_sharing_after_cargo"] = True
        if not shared:
            assert physical(a) == row["before_a"] and physical(b) == row["before_b"]
            assert extension == "rlib"
            for library in (a, b):
                cargo_alias = library.parent.parent / "libprobe_dep.rlib"
                assert cargo_alias.samefile(library) and digest(cargo_alias) == row["shared_checksum"]
            checks[profile][extension]["primary_hardlink_alias_preserved"] = True
    return dict(filesystem="Btrfs", toolchain=command(rustc, "--version"), binary_sha256=digest(binary),
                binary_version=command(binary, "--version"), registered_linked_worktrees=2,
                default_off_independent_maps_preserved=True, default_off=off, enabled=on,
                built_package=build_package, artifacts=checks, cargo=cargo_runs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("scratch", type=Path)
    args = parser.parse_args()
    results = {}
    for label, package in (("primary_library", "probe_dep"), ("transitive_dependency", "probe_prime")):
        with tempfile.TemporaryDirectory(prefix="cargo-cli-", dir=args.scratch.resolve(strict=True)) as folder:
            results[label] = trial(args.binary.resolve(strict=True), Path(folder), package)
    print(json.dumps(results, indent=2))
