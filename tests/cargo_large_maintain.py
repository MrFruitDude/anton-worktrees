"""Test native Cargo consumers, paused large ranges and independent writes on Linux Btrfs."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

from bun_large_rescan import layout

LIMIT = 16 << 20
PROFILES = ("debug", "release")


def run(binary, scratch):
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        base = Path(tmp)
        repo, peer = base / "source", base / "peer"
        env = {
            "HOME": str(base),
            "PATH": "/usr/bin:/bin",
            "STRATA_HOME": str(base / "state"),
            "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        def cmd(*args, cwd=None, extra=None):
            return subprocess.run(
                args,
                cwd=cwd,
                env=env | (extra or {}),
                check=True,
                capture_output=True,
                text=True,
                timeout=180,
            ).stdout.strip()

        rustc = subprocess.check_output(["rustup", "which", "rustc"], text=True).strip()
        cargo = subprocess.check_output(["rustup", "which", "cargo"], text=True).strip()
        assert cmd("findmnt", "-T", base, "-no", "FSTYPE") == "btrfs"
        cmd("git", "init", "-qb", "main", repo)
        for name in ("app", "dep"):
            (repo / name / "src").mkdir(parents=True)
        (repo / "Cargo.toml").write_text(
            '[workspace]\nmembers=["app","dep"]\nresolver="3"\n'
        )
        (repo / "dep/Cargo.toml").write_text(
            '[package]\nname="payload"\nversion="0.1.0"\nedition="2024"\n'
        )
        (repo / "dep/build.rs").write_text("""
use std::{env,fs,path::Path};
fn main() {
    let mut value = 7u32;
    let data: Vec<u8> = (0..(20*1024*1024+21)).map(|_| {
        value ^= value << 13;
        value ^= value >> 17;
        value ^= value << 5;
        value as u8
    }).collect();
    fs::write(Path::new(&env::var_os("OUT_DIR").unwrap()).join("data"), data).unwrap();
}
""")
        (repo / "dep/src/lib.rs").write_text(
            'pub const DATA: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/data"));\npub fn length() -> usize { DATA.len() }\n'
        )
        (repo / "app/Cargo.toml").write_text(
            '[package]\nname="reader"\nversion="0.1.0"\nedition="2024"\n[dependencies]\npayload={path="../dep"}\n'
        )
        (repo / "app/src/main.rs").write_text(
            'fn main() { assert_eq!(payload::DATA[0], 231); println!("{}",payload::length()); }\n'
        )
        (repo / ".gitignore").write_text("/target/\n")
        cmd(cargo, "generate-lockfile", "--offline", cwd=repo, extra={"RUSTC": rustc})
        cmd("git", "-C", repo, "add", ".")
        cmd(
            "git",
            "-C",
            repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        cmd("git", "-C", repo, "worktree", "add", "-q", "--detach", peer)
        flags = ["--remap-path-prefix=" + str(w) + "=/fixture" for w in (repo, peer)]
        build = {
            "RUSTC": rustc,
            "CARGO_INCREMENTAL": "0",
            "CARGO_ENCODED_RUSTFLAGS": "\x1f".join(flags),
        }

        def build_reader(work, profile):
            lines = cmd(
                cargo,
                "build",
                "--offline",
                "--message-format=json",
                *(["--release"] if profile == "release" else []),
                "-p",
                "reader",
                cwd=work,
                extra=build,
            )
            return {
                msg["target"]["name"]: msg
                for line in lines.splitlines()
                if (msg := json.loads(line))["reason"] == "compiler-artifact"
            }

        files = []

        def digest(path):
            with path.open("rb") as f:
                return hashlib.file_digest(f, "sha256").hexdigest()

        for profile in PROFILES:
            artifacts = []
            for work in (repo, peer):
                build_result = build_reader(work, profile)["payload"]
                artifacts.append(
                    {
                        Path(name).suffix: Path(name).relative_to(work)
                        for name in build_result["filenames"]
                    }
                )
            assert artifacts[0] == artifacts[1], artifacts
            assert {".rlib", ".rmeta"} <= artifacts[0].keys(), artifacts[0]
            for ext in (".rlib", ".rmeta"):
                rel = artifacts[0][ext]
                path, other = repo / rel, peer / rel
                assert path.stat().st_nlink == other.stat().st_nlink == 1
                assert path.stat().st_size > LIMIT and digest(path) == digest(other)
                files.append(
                    {
                        "rel": str(rel),
                        "size": path.stat().st_size,
                        "sha256": digest(path),
                        "inodes": [path.stat().st_ino, other.stat().st_ino],
                    }
                )
        cmd(binary, "register", repo)

        def maintain(on):
            return json.loads(
                cmd(
                    binary,
                    "maintain",
                    extra={"STRATA_CARGO_OUTPUTS": "1"} if on else {},
                )
            )

        assert "cargo_outputs" not in maintain(False)
        for f in files:
            for work in (repo, peer):
                fd = os.open(work / f["rel"], os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            assert layout(repo / f["rel"]) != layout(peer / f["rel"])
        calls = []
        for _ in range(80):
            row = maintain(True)
            profiles = row["cargo_outputs"]
            assert (
                sum(
                    r[k]
                    for r in profiles.values()
                    for k in (
                        "bytes_submitted",
                        "bytes_skipped_mapped_shared",
                        "bytes_skipped_verified_pair",
                    )
                )
                <= LIMIT
            )
            assert all(
                r.get("large_max_window_bytes", 0) <= 4 << 20 for r in profiles.values()
            )
            calls.append(profiles)
            if row["status"] == "idle":
                break
        else:
            raise RuntimeError("did not drain")
        accepted = sum(v["bytes_accepted"] for p in calls for v in p.values())
        assert accepted == sum(f["size"] for f in files), (accepted, files)
        relinks = []
        for profile in PROFILES:
            for work in (repo, peer):
                # Change the application to prove Cargo really relinks it.
                source = work / "app/src/main.rs"
                original = source.read_bytes()
                source.write_bytes(original + b"// force the downstream relink\n")
                artifacts = {
                    name: msg["fresh"]
                    for name, msg in build_reader(work, profile).items()
                }
                assert artifacts["reader"] is False and artifacts["payload"] is True, (
                    artifacts
                )
                assert cmd(work / "target" / profile / "reader") == str(
                    20 * 1024 * 1024 + 21
                )
                relinks.append(
                    {"profile": profile, "worktree": work.name, "freshness": artifacts}
                )
                source.write_bytes(original)
                assert not cmd("git", "-C", work, "status", "--porcelain")
        for f in files:
            a, b = (w / f["rel"] for w in (repo, peer))
            assert [a.stat().st_ino, b.stat().st_ino] == f["inodes"] and digest(
                a
            ) == digest(b) == f["sha256"]
            with b.open("r+b") as stream:
                before = stream.read(1)
                stream.seek(0)
                stream.write(bytes([before[0] ^ 1]))
            assert digest(a) == f["sha256"] and digest(b) != f["sha256"]
        return {
            "status": "COMPLETE",
            "files": files,
            "accepted": accepted,
            "passes": calls,
            "cargo_runs": len(relinks),
            "relinks": relinks,
            "worker_sha256": digest(binary),
            "cargo": cmd(cargo, "--version"),
            "rustc": cmd(rustc, "--version"),
        }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "scratch", "output"):
        p.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=True)
    a = p.parse_args()
    a.output.write_text(json.dumps(run(a.binary, a.scratch), indent=2) + "\n")
