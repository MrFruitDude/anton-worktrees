"""Run bundled Git pack tools against standalone synthetic fixtures."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import runpy
import subprocess
import tempfile
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[1]


def transform(bin_dir, root):
    bench = runpy.run_path(str(SOURCE / "transform/qualify.py"))
    repo = bench["sibling_fixture"](root)
    native = bench["write_native_pack"](repo, root / "native", ofs=True)
    output = root / "transformed"
    output.mkdir()
    tools = SimpleNamespace(transform=bin_dir / "aligned-pack-transform",
                            writer=bin_dir / "aligned-pack")
    return bench["benchmark"](tools, output, "sibling-ofs", repo, native, [])


def layouts(bin_dir, root):
    geometry = runpy.run_path(str(SOURCE / "capacity.py"))
    asset = root / "asset.bin"
    data = random.Random(529).randbytes(131072 + 37)
    with asset.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    oid = subprocess.check_output(["git", "hash-object", asset], text=True).strip()
    manifest = root / "manifest.tsv"
    manifest.write_text(f"{oid}\t{asset}\n")
    writer = bin_dir / "aligned-pack"
    reference = root / "buffered.pack"
    expected_map = subprocess.check_output([writer, "--bind-map", reference, manifest])
    expected = reference.read_bytes()
    result = {}
    for flag in ("--clone-layout", "--pack-readback"):
        pack = root / (flag[2:] + ".pack")
        actual_map = subprocess.check_output([writer, "--bind-map", flag, pack, manifest])
        assert actual_map == expected_map and pack.read_bytes() == expected
        subprocess.run(["git", "index-pack", "--strict", pack], cwd=root, check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        source_map, pack_map = (geometry["maps"](path) for path in (asset, pack))
        _, *spans = actual_map.decode().splitlines()
        assert spans
        for row in spans:
            actual_oid, packed, source, length = row.split("\t")
            assert actual_oid == oid
            packed, source, length = map(int, (packed, source, length))
            assert geometry["mapped_pieces"](source_map, source, length) == geometry["mapped_pieces"](pack_map, packed, length)
        result[flag] = dict(pack_sha256=hashlib.sha256(expected).hexdigest(),
                            strict_index=True, identical_bound_map=True, shared_spans=len(spans))
    return result


def singleton(bin_dir, root):
    bench = runpy.run_path(str(SOURCE / "mac-writer/qualify.py"))
    data = b"A" * 4096 + random.Random(518).randbytes(61440) + b"short trailing text"
    tools = SimpleNamespace(writer=bin_dir / "mac-aligned-pack")
    result = bench["verify"](tools, root, "same-offset-blob", data)
    assert result["status"] == "published" and result["native_git_strict"]
    if os.uname().sysname == "Linux":
        assert result["verified_physical_bytes"] == result["aligned_bytes"] > 0
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("transform", "singleton", "layouts"))
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve(strict=True), prefix="kit-smoke-") as folder:
        root = Path(folder)
        if args.mode in ("singleton", "layouts"):
            if os.uname().sysname == "Linux":
                fs = subprocess.check_output(["findmnt", "-no", "FSTYPE", "-T", root], text=True)
                assert fs.strip() == "btrfs"
                subprocess.run(["chattr", "+m", root], check=True)
            else:
                assert args.mode == "singleton"
                device = subprocess.check_output(["/bin/df", "-P", root], text=True).splitlines()[-1].split()[0]
                assert "APFS" in subprocess.check_output(["/usr/sbin/diskutil", "info", device], text=True)
            check = singleton if args.mode == "singleton" else layouts
            report = check(args.bin_dir.resolve(strict=True), root)
        else:
            report = transform(args.bin_dir.resolve(strict=True), root)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
