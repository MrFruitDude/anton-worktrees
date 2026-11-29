"""Check that an integrated fork is eligible for idle advance."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import tempfile

HERE = Path(__file__).resolve().parent
LAB = runpy.run_path(str(HERE.parent / "verify.py"))
run = LAB["run"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("candidate", "writer", "packer", "inventory", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve(strict=name != "output"))
    assert not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="cf-idle-", dir=args.scratch) as content:
        root = Path(content)
        source, store = root/"source", root/"store"
        source.mkdir()
        store.mkdir(mode=0o700)
        fixture = {}
        LAB["APP"]["prepare"](args, source, fixture)
        anchor = json.loads((source/"fixture.json").read_text())
        layers = source/"original-layers"
        for index, attributes in enumerate(anchor["target_dirs"]):
            target = layers / f"upper-{index:02}"
            target.mkdir()
            target.chmod(attributes["mode"])
            os.utime(target, ns=(attributes["mtime_ns"],)*2)
            (layers / f"work-{index:02}").mkdir()
        seed = root/"legacy-clean"
        first = json.loads(run(args.packer, "close", source/"base.anton", source/"seed.side",
                               layers, seed, "--base-metadata", source/"base-meta"))
        assert first["outcome"] == "unchanged"
        generation = store/"generation-1"
        fork = json.loads(run(args.candidate, "fork", seed, generation))
        assert Path(fork["layers"]).parent == generation
        assert not Path(fork["layers"]).samefile(first["layers"])
        data = (generation/"reopen.json").read_bytes()
        assert hashlib.sha256(data).digest() == (generation/"reopen.sha256").read_bytes()
        assert len(json.loads(data)["idle_proof"]["roots"]) == len(anchor["target_dirs"])
        pointer = store/"current"
        pointer.symlink_to(generation.name)
        decision = json.loads(run(args.candidate, "advance", store))
        assert decision["outcome"] == "unchanged" and decision["capture"]["idle_fast_path"] is True
        assert os.readlink(pointer) == generation.name and not (store/"generation-2").exists()
        assert (generation/"reopen.json").read_bytes() == data
    assert not root.exists()
    result = dict(state="complete", fork_from_legacy_receipt=True, fork_roots=len(anchor["target_dirs"]),
                  idle_fast_path=True, current_unchanged=True, successor_not_created=True, scratch_removed=True,
                  binary_sha256=LAB["digest"](args.candidate), runner_sha256=LAB["digest"](Path(__file__)))
    with args.output.open("x") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
