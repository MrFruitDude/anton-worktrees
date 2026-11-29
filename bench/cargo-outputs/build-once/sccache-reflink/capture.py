"""Capture one release sccache key and exact rustc object from disposable Cargo builds."""
import argparse
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
import tomllib
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from cache_trial import digest
import zerocopy_trial as fixture


def capture(cargo, registry, lock, binary):
    root = HERE.parent / "sccache"
    evidence = json.loads((root / "results.json").read_text())
    assert digest(binary) == evidence["binary_sha256"]
    spec = importlib.util.spec_from_file_location("sccache_control", root / "run.py")
    control = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(control)
    assert control.subprocess.check_output([cargo, "-V"], text=True).strip() == evidence["cargo"]
    with (tempfile.TemporaryDirectory(prefix="capture-", dir=HERE) as folder,
          tempfile.TemporaryDirectory(prefix="scc-", dir="/tmp") as socket,
          control.private_server(Path(folder), binary, socket) as (daemon, cli, _, _)):
        temp = Path(folder)
        wrapper = {key: daemon[key] for key in ("SCCACHE_DIR", "SCCACHE_SERVER_UDS")}
        wrapper["RUSTC_WRAPPER"] = str(binary)
        recorded = []
        original = fixture.build

        def observe(tree, env, profile, only=False):
            phase, path = original(tree, env, profile, only)
            if len(recorded) < 2:
                recorded.append((tree.name, path, digest(path), path.stat().st_mode & 0o777, path.stat().st_size))
            return phase, path

        with patch.object(fixture, "build", observe):
            fixture.trial(temp, cargo, registry, tomllib.loads(lock.read_text()), "release", False, wrapper)
        stats = json.loads(cli("--show-stats", "--stats-format", "json"))["stats"]
        assert stats["cache_misses"]["counts"] == stats["cache_hits"]["counts"] == {"Rust": 1}
        source, peer = recorded
        assert source[0] == "a" and peer[0] == "b" and source[2:] == peer[2:]
        entry, = [file for file in Path(daemon["SCCACHE_DIR"]).rglob("*") if file.is_file()
                  and len(file.name) == 64 and all(ch in "0123456789abcdef" for ch in file.name)
                  and zipfile.is_zipfile(file)]
        with zipfile.ZipFile(entry) as archive:
            slots = archive.namelist()
        result_folder = HERE / "entry"
        result_folder.mkdir(exist_ok=True)
        destination = result_folder / entry.name
        shutil.copyfile(entry, destination)
        return {"cargo": evidence["cargo"], "sccache": evidence["sccache"], "key": entry.name,
                "archive_relative_path": str(destination.relative_to(HERE)), "archive_sha256": digest(destination),
                "archive_bytes": destination.stat().st_size, "slots": slots,
                "compiler_filename": source[1].name, "compiler_sha256": source[2], "output_mode": source[3],
                "output_bytes": source[4], "stats": stats}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cargo", "registry", "lock", "sccache"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    meta = capture(*(getattr(args, name).resolve(strict=True)
                     for name in ("cargo", "registry", "lock", "sccache")))
    (HERE / "capture.json").write_text(json.dumps(meta, indent=2) + "\n")
