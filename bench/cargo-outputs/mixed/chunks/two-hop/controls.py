"""Check donor-depth limits, backward compatibility, and publication behavior."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile


def read_footer(path):
    with path.open("rb") as f:
        f.seek(-24, 2)
        start, dictionary, magic = struct.unpack("<QQ8s", f.read(24))
        f.seek(start)
        index = json.loads(f.read(path.stat().st_size - start - 24))
    return start, dictionary, magic, index


def rewrite(source, destination, start, dictionary, magic, index):
    with source.open("rb") as inp, destination.open("xb") as out:
        remain = start
        while remain:
            data = inp.read(min(1 << 20, remain))
            if not data:
                raise EOFError()
            out.write(data)
            remain -= len(data)
        out.write(json.dumps(index, separators=(",", ":")).encode())
        out.write(struct.pack("<QQ8s", start, dictionary, magic))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("tool", "legacy-tool", "legacy", "archive", "manifest", "scratch"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    start, dictionary, magic, index = read_footer(args.archive)
    assert magic == b"ANTLAB05"
    depths = []
    prior = None
    test_id = None
    for i, chunk in enumerate(index["chunks"]):
        depths.append(0 if "b" not in chunk else 1 + depths[chunk["b"]])
        if prior is not None and chunk["stored"] < chunk["raw"]:
            test_id = i
            break
        if depths[i] == 2:
            prior = i
    assert test_id is not None and prior is not None
    manifest = json.loads(args.manifest.read_text())
    rel, expected = next((p, r) for p, r in sorted(manifest["groups"][0]["files"].items()) if r["bytes"] >= 4096)
    with (Path(manifest["groups"][0]["root"]) / rel).open("rb") as f:
        expected_bytes = f.read(4096)
    def direct(tool, archive):
        return subprocess.run([tool, "read", archive, "tree-00/" + rel, "0", "4096"], capture_output=True)
    assert direct(args.tool, args.legacy).stdout == expected_bytes
    assert direct(args.tool, args.archive).stdout == expected_bytes
    assert direct(args.legacy_tool, args.archive).returncode != 0
    with tempfile.TemporaryDirectory(dir=args.scratch) as folder:
        root = Path(folder)
        corrupted = root / "invalid"
        original = index["chunks"][test_id]["b"] if "b" in index["chunks"][test_id] else None
        index["chunks"][test_id]["b"] = prior
        rewrite(args.archive, corrupted, start, dictionary, magic, index)
        bad = direct(args.tool, corrupted)
        assert bad.returncode != 0 and b"donor chain exceeds format limit" in bad.stderr
        if original is None:
            del index["chunks"][test_id]["b"]
        else:
            index["chunks"][test_id]["b"] = original
        index["chunks"][prior]["raw"] = (1 << 20) + 1
        overlarge = root / "overlarge"
        rewrite(args.archive, overlarge, start, dictionary, magic, index)
        bad_size = direct(args.tool, overlarge)
        assert bad_size.returncode and b"two-hop block exceeds decoder bound" in bad_size.stderr

        small = root / "small"
        small.write_bytes(expected_bytes)
        tiny = root / "small.json"
        tiny.write_text(json.dumps({"groups":[{"root":str(root),"files":{
            "small":{"bytes":len(expected_bytes),"sha256":hashlib.sha256(expected_bytes).hexdigest()}}}]}))
        no_chain = root / "no-chain"
        subprocess.run([args.tool, "pack", tiny, no_chain, "gear", "4096", "1", "0", "true"], check=True, capture_output=True)
        assert read_footer(no_chain)[2] == b"ANTLAB03"
        old = subprocess.run([args.legacy_tool,"read",no_chain,"tree-00/small","0","4096"],capture_output=True,check=True)
        assert old.stdout == expected_bytes
        published = root / "existing"
        published.write_bytes(b"owned")
        check = subprocess.run([args.tool,"pack",args.manifest,published,"gear","4096","12","114688","true"],capture_output=True)
        assert check.returncode and published.read_bytes() == b"owned"
    print(json.dumps(dict(state="COMPLETE", legacy_read=True, new_read=True, legacy_reader_declined=True,
                          excessive_depth_declined=True, oversized_two_hop_blocks_declined=True,
                          no_second_hop_remains_legacy_readable=True, existing_output_preserved=True)))


if __name__ == "__main__":
    main()
