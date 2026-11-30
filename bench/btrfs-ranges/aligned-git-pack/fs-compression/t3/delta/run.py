#!/usr/bin/env python3
"""Reuse packaged T3's native checkout holdout for aligned plain and delta-base packs."""
import argparse
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1] / "run.py"
namespace = runpy.run_path(str(BASE))
trial = namespace["profile"]
measure = namespace["measure"]
sha = namespace["sha"]
output = namespace["output"]
ORDERS = (("plain", "delta-base"), ("delta-base", "plain"))


def compare_profile(root, arm, args, writer, files, payloads):
    native = namespace["git"]
    measured_reads = []
    verification = {}

    def checked_objects(env, repo, fsck_result):
        index, = (repo / ".git/objects/pack").glob("pack-*.idx")
        detail = native(env, repo, "verify-pack", "-v", index).decode().splitlines()
        objects = {line.split()[0]: line.split() for line in detail
                   if line and len(line.split()[0]) == 40}
        assert set(files) <= set(objects)
        expected_helpers = set()
        for oid in files:
            row = objects[oid]
            assert row[1] == "blob"
            if arm == "plain":
                assert len(row) == 5
            else:
                assert len(row) == 7 and row[-2] == "1"
                helper = row[-1]
                assert helper not in files and helper in objects
                assert len(objects[helper]) == 5 and objects[helper][1] == "blob"
                base = native(env, repo, "cat-file", "blob", helper)
                source = payloads[oid]
                marker = b"\0Anton aligned Git base\0" + oid.encode("ascii")
                assert len(marker) == 64 and base == source + marker
                expected_helpers.add(helper)
        assert set(objects) == set(files) | expected_helpers
        assert len(expected_helpers) == (8 if arm == "delta-base" else 0)
        reachable = set(line.split()[0] for line in native(env, repo, "rev-list", "--objects", "--all").decode().splitlines())
        assert set(files) <= reachable and not (expected_helpers & reachable)
        messages = fsck_result.decode().splitlines()
        expected_messages = {f"dangling blob {oid}" for oid in expected_helpers}
        assert set(messages) <= expected_messages
        return dict(fsck_messages=messages, unreachable_helper_oids=sorted(expected_helpers),
                    reachable_original_blobs_verified=True)

    def check_git(env, repo, *commands, **kwargs):
        if commands == ("fsck", "--full"):
            elapsed, native_result = measure(lambda: native(env, repo, *commands, **kwargs))
            extra, evidence = measure(lambda: checked_objects(env, repo, native_result))
            verification.update(evidence, fsck=elapsed, separate_harness_verification=extra)
            return b""
        if commands[:2] == ("cat-file", "blob") and len(measured_reads) < len(files):
            elapsed, value = measure(lambda: native(env, repo, *commands, **kwargs))
            oid = commands[2]
            assert oid in files and value == payloads[oid]
            measured_reads.append(dict(oid=oid, bytes=len(value), **elapsed))
            return value
        return native(env, repo, *commands, **kwargs)

    child = SimpleNamespace(writer=writer, t3=args.t3, rpc_js=args.rpc_js)
    with patch.dict(trial.__globals__, {"git": check_git}):
        result = trial(root, "aligned", child, files, payloads)
    assert len(measured_reads) == 8
    assert result["accepted_pack_sharing_bytes"] == 7000064
    assert result["accepted_source_sharing_bytes"] == 84193980
    result["arm"] = arm
    result["pack_interop_and_helper_checks"] = verification
    result["native_git_unpack_reads"] = measured_reads
    result["operational_ms_excluding_extra_helper_validation"] = (
        result["operational_ms"] - verification["separate_harness_verification"]["wall_ms"]
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plain", "delta", "t3", "bundle", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    args.delta = args.delta.resolve(strict=True)
    args.plain = args.plain.resolve(strict=True)
    assert sha(args.t3) == "bdbc8b5e0ef10a146f212994e1c4c8ab83de31295be35af0981eba886f889533"
    assert sha(args.bundle) == "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
    assert sha(args.plain) == "813a38b388386071dc8008b36974774de6fcdffa96e673e87663527a6ed17a61"
    mount = output("findmnt", "-n", "-o", "FSTYPE,OPTIONS", "-T", args.scratch)
    assert mount.startswith("btrfs ") and "compress=zstd:3" in mount
    assert shutil.disk_usage(args.scratch).free > 1 << 30
    report = dict(status="RUNNING", profiles=[], orders=ORDERS,
                  t3=output(args.t3, "--version"), git=output("git", "--version"),
                  t3_sha256=sha(args.t3), kernel=os.uname().release,
                  plain_sha256=sha(args.plain), delta_sha256=sha(args.delta),
                  filesystem="Btrfs compress=zstd:3")

    def checkpoint():
        tmp = args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        tmp.replace(args.output)

    with tempfile.TemporaryDirectory(prefix="t3-delta-pack-", dir=args.scratch) as folder:
        base = Path(folder)
        args.rpc_js = base / "persistent.mjs"
        args.rpc_js.write_text(namespace["NODE_RPC"])
        shim = base / "delta-wrapper"
        shim.write_text(f'#!/bin/sh\nexec {shlex.quote(str(args.delta))} --delta-base "$@"\n')
        shim.chmod(0o700)
        files, payloads = namespace["selection"](args.bundle, base)
        report["fixture"] = files
        checkpoint()
        for block, order in enumerate(ORDERS, 1):
            for position, arm in enumerate(order, 1):
                print(block, arm, flush=True)
                with tempfile.TemporaryDirectory(prefix="trial-", dir=base) as child:
                    before = os.getloadavg()
                    row = compare_profile(Path(child) / "arm", arm, args,
                                          shim if arm == "delta-base" else args.plain, files, payloads)
                    row.update(block=block, position=position, load_before=before, load_after=os.getloadavg())
                    report["profiles"].append(row)
                    checkpoint()
    report["status"] = "COMPLETE"
    checkpoint()


if __name__ == "__main__":
    main()
