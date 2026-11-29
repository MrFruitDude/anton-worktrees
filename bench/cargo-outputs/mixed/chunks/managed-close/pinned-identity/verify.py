"""Check live shared mappings and hardlinks after pinning a file before first open."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent


def inside(probe, args, root):
    run = probe["run"]
    fixture = runpy.run_path(str(HERE.parent / "native-fallback" / "verify.py"))
    rel, stamp = probe["REL"], probe["STAMP"]
    artifact = json.loads((root / "artifact.json").read_text())
    paths = [root / f"view-{i}" / rel.relative_to("target") for i in range(4)]
    for i in range(4):
        (root / f"view-{i}").mkdir()
    side = root / "empty.side"
    manifest = root / "pins.json"
    metadata = dict(mode=0o640, uid=os.geteuid(), gid=os.getegid(),
                    mtime_seconds=stamp // 10**9, mtime_nanoseconds=stamp % 10**9)
    records = [dict(path=f"tree-{i:02}/{rel}", size=artifact["bytes"], sha256=artifact["sha256"],
                    metadata=metadata) for i in range(4)]
    manifest.write_text(json.dumps(dict(files=records)))
    run(args.checkpoint, "pack-metadata", root / "base.anton", root, root / "empty.json", side)
    native = probe["exercise"]("native", [root / f"source-{i}" / rel for i in range(4)], artifact)
    layers = root / "pinned"
    with fixture["lower"](root, args.mount, side, "pin") as lower, ExitStack() as overlays:
        start = time.monotonic_ns()
        pin = json.loads(run(args.pin, lower, manifest, layers))
        elapsed = (time.monotonic_ns() - start) / 1e6
        upper_inodes = [os.stat(layers / f"upper-{i:02}" / rel.relative_to("target")).st_ino for i in range(4)]
        assert len(set(upper_inodes)) == 4
        for i in range(4):
            fixture["overlay"](overlays, layers, root / f"view-{i}", lower, i)
        pinned = probe["exercise"]("pinned", paths, artifact)
        assert all(probe["digest"](lower / f"tree-{i:02}" / rel) == artifact["sha256"] for i in range(4))
    with fixture["lower"](root, args.mount, side, "reopen") as lower, ExitStack() as overlays:
        for i in range(4):
            fixture["overlay"](overlays, layers, root / f"view-{i}", lower, i)
        assert [probe["digest"](path) for path in paths] == pinned["hashes_after"]
        alias = paths[0].with_name("local-hardlink")
        same_after = os.path.samefile(paths[0], alias)
        assert all(not p.with_name(alias.name).exists() for p in paths[1:])
    assert native["prior_open_views"]["same_as_native"] and native["links"]["before_write"]["samefile"]
    assert pinned["prior_open_views"]["same_as_native"]
    assert pinned["links"]["before_write"]["samefile"] and same_after
    assert not pinned["before"]["cross_tree_samefile"] and pinned["before"]["cross_tree_lock"]["independent"]
    return dict(artifact=artifact, native=native, pinned=pinned, pin=pin, pin_ms=elapsed,
                writable_inodes=len(set(upper_inodes)), hardlink_identity_after_reopen=same_after,
                independent_edits_recovered=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ("writer", "mount", "checkpoint", "pin", "output", "scratch"):
        ap.add_argument("--" + name, type=Path, required=True)
    ap.add_argument("--archive", type=Path, help="Original Cargo fixture, defaults to a synthetic fixture")
    ap.add_argument("--probe", type=Path, default=HERE.parent / "overlay-identity" / "verify.py")
    ap.add_argument("--working", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args()
    probe = runpy.run_path(str(args.probe))
    if args.working:
        print(json.dumps(inside(probe, args, args.working)))
        return
    if args.output.exists():
        ap.error("choose a new output")
    with tempfile.TemporaryDirectory(prefix="pinned-id-", dir=args.scratch) as temporary:
        root = Path(temporary).resolve()
        probe["projection"](root, args)
        (root / "empty.json").write_text("[]")
        command = ["unshare", "-Urnm", "--propagation", "private", "--",
                   sys.executable, "-B", __file__, *sys.argv[1:], "--working", str(root)]
        result = json.loads(subprocess.check_output(command))
        result.update(filesystem=probe["run"]("findmnt", "-T", root, "-n", "-o", "FSTYPE").strip(),
                      kernel=os.uname().release, sha256={k:probe["digest"](getattr(args,k))
                      for k in ("writer","mount","checkpoint","pin","probe")})
    result.update(state="complete", scratch_removed=not root.exists(), runner_sha256=probe["digest"](Path(__file__)))
    with args.output.open("x") as out:
        json.dump(result, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
