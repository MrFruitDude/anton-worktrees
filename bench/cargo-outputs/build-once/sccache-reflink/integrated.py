"""Drive the optional hit materializer through ordinary sccache wrapper builds."""
from contextlib import contextmanager
import argparse
import importlib.util
import json
import os
import socket
import struct
import subprocess
import time
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import tomllib
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import zerocopy_trial as fixture
from cache_trial import digest, output

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

control = load("control", HERE.parent / "sccache/run.py")
path_fixture = load("path_fixture", HERE.parent / "sccache-path/run.py")

@contextmanager
def foreground(root, binary, socket_root, side):
    endpoint = Path(socket_root) / "server.sock"
    home = root / "daemon-home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C",
           "XDG_CONFIG_HOME": str(home / "config"), "TMPDIR": str(socket_root),
           "SCCACHE_DIR": str(root / "disk-cache"), "SCCACHE_SERVER_UDS": str(endpoint)}
    if side is not None:
        env["SCCACHE_EXPERIMENT_REFLINK_DIR"] = str(side)
    with (root / "daemon.log").open("wb") as log:
        process = subprocess.Popen([binary], cwd=root, env={
            **env, "SCCACHE_START_SERVER": "1", "SCCACHE_NO_DAEMON": "1",
        }, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                assert process.poll() is None, (root / "daemon.log").read_text()
                try:
                    with socket.socket(socket.AF_UNIX) as client:
                        client.connect(str(endpoint))
                        identity = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                    pid, uid, _ = struct.unpack("3i", identity)
                    assert pid == process.pid and uid == os.getuid()
                    assert Path(f"/proc/{pid}/exe").resolve(strict=True) == binary
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    time.sleep(.05)
            else:
                raise RuntimeError("private foreground server not ready")
            def cli(*args):
                return subprocess.check_output([binary, *args], cwd=root, env=env, text=True, timeout=20)
            yield env, cli
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def update_archive_mode(cache, object_name):
    original, = [path for path in cache.rglob("*") if path.is_file() and len(path.name) == 64]
    before = original.stat()
    sha = digest(original)
    with (zipfile.ZipFile(original) as archive, original.open("r+b") as file):
        file.seek(archive.start_dir)
        while True:
            header_start = file.tell()
            header = file.read(46)
            assert header[:4] == b"PK\x01\x02"
            name_len, extra_len, comment_len = struct.unpack_from("<HHH", header, 28)
            name = file.read(name_len).decode()
            if name == object_name:
                current, = struct.unpack_from("<I", header, 38)
                old_mode = current >> 16 & 0o777
                new_mode = 0o640 if old_mode == 0o600 else 0o600
                file.seek(header_start + 38)
                file.write(struct.pack("<I", (current & ~(0o777 << 16)) | (new_mode << 16)))
                file.flush()
                os.fsync(file.fileno())
                break
            file.seek(extra_len + comment_len, os.SEEK_CUR)
    after = original.stat()
    assert (before.st_ino, before.st_size) == (after.st_ino, after.st_size)
    assert sha != digest(original)
    with zipfile.ZipFile(original) as updated:
        assert updated.testzip() is None
        assert (updated.getinfo(object_name).external_attr >> 16) & 0o777 == new_mode
    return {"same_inode": True, "same_length": True, "valid_zip": True,
            "old_mode": old_mode, "new_mode": new_mode,
            "old_sha256": sha, "new_sha256": digest(original)}


def arm(binary, cargo, registry, lock, enabled, siteprobe=False):
    with (tempfile.TemporaryDirectory(prefix="local-", dir=HERE) as folder,
          tempfile.TemporaryDirectory(prefix="scc-", dir="/tmp") as sock):
        root = Path(folder)
        side = root / "sealed"
        side.mkdir(mode=0o700)
        with foreground(root, binary, sock, side if enabled else None) as (env, cli):
            wrapper = {key:env[key] for key in ("SCCACHE_DIR", "SCCACHE_SERVER_UDS")}
            wrapper["RUSTC_WRAPPER"] = str(binary)
            def stats():
                return json.loads(cli("--show-stats", "--stats-format", "json"))["stats"]
            if siteprobe:
                row = path_fixture.test(root, cargo, wrapper, stats)
                assert not list(side.iterdir())
                row["no_sidecar_operations"] = True
                return row
            phases = []
            output_paths = []
            fallbacks = []
            archive_mutation = None
            public_controls = []
            def note(tree, phase, lib):
                metadata = lib.with_suffix(".rmeta")
                phases.append({"name": tree.name, "ms": phase["wall_ms"],
                               "sha": digest(lib), "metadata_sha": digest(metadata),
                               "inode": lib.stat().st_ino, "metadata_inode": metadata.stat().st_ino,
                               "mode": lib.stat().st_mode & 0o777})
                output_paths.append(lib)
            original_build = fixture.build
            def build(tree, build_env, profile, only=False):
                nonlocal archive_mutation
                if tree.name == "b" and len(phases) == 1:
                    expected = tree / output_paths[0].relative_to(root / "a")
                    expected.parent.mkdir(parents=True)
                    for path in (expected, expected.with_suffix(".rmeta")):
                        path.write_bytes(b"wrong public output before cache materialization")
                    public_controls.append("pre-existing public output replaced")
                phase, lib = original_build(tree, build_env, profile, only)
                if len(phases) < 2:
                    note(tree, phase, lib)
                    if tree.name == "b":
                        pristine = lib.read_bytes()
                        lib.write_bytes(b"wrong public output after first hit")
                        assert digest(lib) != phases[0]["sha"]
                        public_controls.append("first public hit output edited")
                        for i in range(7):
                            next_tree = root / f"repeat-{i}"
                            output(["git", "worktree", "add", "-q", "--detach", next_tree, "HEAD"],
                                   root / "source", build_env)
                            if i in (3, 4) and enabled:
                                donors = sorted(item for item in side.rglob("*")
                                                if item.is_file() and item.name != "witness")
                                assert len(donors) == 2
                                for donor in donors:
                                    donor.unlink()
                                    if i == 4:
                                        donor.write_bytes(b"unsealed replacement")
                                fallbacks.append("missing donor" if i == 3 else "unsealed replacement")
                            elif i == 5:
                                archive_mutation = update_archive_mode(Path(env["SCCACHE_DIR"]), lib.name)
                                if enabled:
                                    fallbacks.append("valid in-place same-length archive mode change")
                            result, obj = original_build(next_tree, build_env, profile)
                            assert output([next_tree / "target/release/app"], next_tree, build_env) == "11 98"
                            note(next_tree, result, obj)
                            assert phases[-1]["mode"] == (
                                archive_mutation["new_mode"] if archive_mutation else phases[0]["mode"]
                            )
                        assert digest(lib) != phases[0]["sha"]
                        lib.write_bytes(pristine)
                        assert digest(lib) == phases[0]["sha"]
                return phase, lib
            with patch.object(fixture,"build",build):
                fixture.trial(root,cargo,registry,lock,"release",False,wrapper)
            assert len({phase["sha"] for phase in phases}) == 1
            assert len({phase["inode"] for phase in phases}) == len(phases)
            assert len({phase["metadata_sha"] for phase in phases}) == 1
            assert len({phase["metadata_inode"] for phase in phases}) == len(phases)
            changed, unchanged = output_paths[2:4]
            with changed.open("r+b") as stream:
                stream.write(b"replace!")
            assert digest(changed) != phases[2]["sha"]
            assert digest(unchanged) == phases[3]["sha"]
            retained = [p for p in side.rglob("*") if p.is_file() and p.name != "witness"]
            retained_hashes = sorted(digest(p) for p in retained)
            if enabled:
                assert retained_hashes == sorted([phases[0]["sha"], phases[0]["metadata_sha"]])
            witness = side / "witness"
            events = witness.read_text().splitlines() if witness.exists() else []
            if enabled:
                assert events == (["populate"] + ["clone"] * 4 + ["fallback", "populate", "clone"] * 3 + ["clone"]), events
            result = {"enabled": enabled, "phases": phases, "events": events, "stats": stats(),
                      "binary_sha256": digest(binary), "fallback_controls": fallbacks,
                      "retained_logical_bytes": sum(p.stat().st_size for p in retained),
                      "retained_st_blocks_bytes": sum(p.stat().st_blocks * 512 for p in retained),
                      "private_write_isolation": True, "archive_mutation": archive_mutation,
                      "public_controls": public_controls}
            assert result["stats"]["cache_hits"]["counts"] == {"Rust": 8}
            assert result["stats"]["cache_misses"]["counts"] == {"Rust": 1}
            return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("stock", "candidate", "cargo", "registry", "lock", "output"):
        parser.add_argument("--"+flag, type=Path, required=True)
    args = parser.parse_args()
    stock, candidate, cargo, registry, lock = (path.resolve(strict=True) for path in
        (args.stock, args.candidate, args.cargo, args.registry, args.lock))
    locked = tomllib.loads(lock.read_text())
    raw = {"state": "running", "runs":[],
           "runner_sha256": digest(Path(__file__)),
           "patch_sha256": digest(HERE / "integrated.patch")}
    for pair, order in enumerate((((stock, False), (candidate, True)), ((candidate, True), (stock, False))), 1):
        for binary, enabled in order:
            row = arm(binary, cargo, registry, locked, enabled)
            raw["runs"].append(dict(row, pair=pair))
            args.output.write_text(json.dumps(raw,indent=2)+"\n")
            print(pair, enabled, [item["ms"] for item in row["phases"]], flush=True)
    raw["siteprobe"]=arm(candidate,cargo,registry,locked,True,siteprobe=True)
    assert all(row["passed"] for row in raw["siteprobe"]["checkouts"])
    assert raw["siteprobe"]["checkouts"][-1]["stats"]["cache_hits"]["counts"]=={}
    raw["state"]="complete"
    args.output.write_text(json.dumps(raw,indent=2)+"\n")

if __name__=="__main__":
    main()
