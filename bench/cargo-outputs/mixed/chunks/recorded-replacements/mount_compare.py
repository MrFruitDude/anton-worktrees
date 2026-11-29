"""One matched native vs precheckpointed capacity trial for recorded replacements."""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import importlib.util
import itertools
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

INVENTORY = "77ff6817be274409d985f1372d412deef408e8f960b25eb5636422a833f99c97"
BASE = "07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853"


def read_input(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME), "rb")


def sha(path):
    with read_input(path) as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def derive(groups):
    choices, counts = {}, Counter()
    for (i, left), (j, right) in itertools.combinations(enumerate(groups), 2):
        for rel in sorted(left["files"].keys() | right["files"].keys()):
            a, b = left["files"].get(rel), right["files"].get(rel)
            if a is None or b is None:
                counts["present_in_one_tree"] += 1
            elif a["sha256"] == b["sha256"]:
                counts["unchanged"] += 1
            elif a["bytes"] != b["bytes"]:
                counts["changed_length"] += 1
            else:
                counts["changed_equal_length"] += 1
                choices.setdefault((i, rel), j)
    return choices, counts


@contextmanager
def lower_mount(capacity, binary, archive, sidecar, lower, endpoint):
    with (lower.parent / "fuse.log").open("wb") as log:
        child = subprocess.Popen([binary, archive, sidecar, lower, endpoint, "--no-open"], stdout=log, stderr=log)
        try:
            until = time.monotonic() + 15
            while not os.path.ismount(lower):
                if child.poll() is not None or time.monotonic() > until:
                    raise RuntimeError((lower.parent / "fuse.log").read_text())
                time.sleep(0.01)
            yield
        finally:
            try:
                if os.path.ismount(lower):
                    capacity.command("umount", lower)
            finally:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()


def telemetry(sock):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(str(sock))
        with client.makefile() as handle:
            return json.load(handle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "archive", "tool", "mount-binary", "capacity-harness", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    if args.output.exists():
        parser.error("a new result path is required")
    namespace = os.readlink("/proc/self/ns/mnt")
    prior = os.environ.get("ANTON_RECORDED_PARENT_NS")
    if prior is None:
        env = os.environ | {"ANTON_RECORDED_PARENT_NS": namespace}
        os.execvpe("unshare", ["unshare", "-Urnm", "--", sys.executable, "-B", *sys.argv], env)
    assert prior != namespace
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        os.environ.pop(key, None)
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_COUNT="0",
                      GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")

    spec = importlib.util.spec_from_file_location("capacity", args.capacity_harness)
    capacity = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(capacity)
    assert sha(args.inventory) == INVENTORY and sha(args.archive) == BASE
    groups = json.loads(args.inventory.read_text())["groups"]
    choices, counts = derive(groups)
    assert len(choices) == 101 and counts == {
        "unchanged": 5112, "changed_equal_length": 371, "changed_length": 594,
        "present_in_one_tree": 4126,
    }
    expected = []
    rows = []
    edits = {}
    for i, group in enumerate(groups):
        for rel, prior_record in sorted(group["files"].items()):
            relative = Path(rel)
            assert relative.parts[0] == "target" and ".." not in relative.parts
            j = choices.get((i, rel), i)
            src = Path(groups[j]["root"]) / rel
            rows.append((i, rel, prior_record, src))
            if i != j:
                record = groups[j]["files"][rel]
                edits[i, rel] = record["sha256"]
                expected.append({"path": f"tree-{i:02}/{rel}", "before": prior_record["sha256"],
                                 "bytes": record["bytes"], "after": record["sha256"]})
    total = sum(row["bytes"] for row in expected)
    assert len(groups) == 12 and len(rows) == 1480 and total == 270195217
    report = {"state": "running", "inputs": len(rows), "trees": len(groups),
              "tree_pairs": len(groups) * (len(groups) - 1) // 2, "counts": counts,
              "replaced_paths": len(expected), "replacement_logical_bytes": total,
              "inventory_sha256": INVENTORY, "archive_sha256": BASE, "tool_sha256": sha(args.tool),
              "mount_sha256": sha(args.mount_binary), "capacity_harness_sha256": sha(args.capacity_harness),
              "runner_sha256": sha(Path(__file__)),
              "kernel": os.uname().release, "mkfs": capacity.command("mkfs.btrfs", "--version"),
              "arms": {}}

    def save():
        tmp = args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        tmp.replace(args.output)

    save()
    try:
        with tempfile.TemporaryDirectory(prefix="recorded-mount-", dir=args.scratch) as d:
            root = Path(d)
            stock, patched = (root / key for key in ("stock", "mount"))
            stock.mkdir()
            patched.mkdir()
            with tempfile.TemporaryDirectory(prefix="build-sidecar-", dir=root) as staging:
                private = Path(staging)
                upper = private / "upper"
                upper.mkdir()
                for i, rel, _, source in rows:
                    if (i, rel) not in edits:
                        continue
                    target = upper / f"upper-{i:02}" / Path(rel).relative_to("target")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with read_input(source) as src, target.open("xb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                    assert sha(target) == edits[i, rel]
                oracle = private / "expected.json"
                oracle.write_text(json.dumps(expected))
                sidecar = patched / "changes.side"
                packed = json.loads(capacity.command(args.tool, "pack", args.archive, upper, oracle, sidecar))
                assert packed["files"] == len(expected) and sidecar.stat().st_size == 123120
                report["sidecar_pack"] = packed
                report["sidecar_sha256"] = sha(sidecar)
            assert not list(root.glob("build-sidecar-*"))
            trees = capacity.make_trees(stock, groups)
            capacity.copy_inputs(rows, trees)
            count = capacity.verify(rows, trees, edits)
            report["arms"]["stock"] = {"capacity": capacity.capacity(stock, root), "verified": count,
                                         "git_status_clean": len(trees)}
            save()
            print("stock", report["arms"]["stock"], flush=True)
            archive = patched / "artifacts.pack"
            with read_input(args.archive) as src, archive.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            assert sha(archive) == BASE
            layers = patched / "layers"
            lower = root / "lower"
            layers.mkdir()
            lower.mkdir()
            trees = capacity.make_trees(patched, groups)
            endpoint = root / "fuse.sock"
            with lower_mount(capacity, args.mount_binary, archive, sidecar, lower, endpoint):
                with capacity.connect(layers, trees, lower):
                    count = capacity.verify(rows, trees, edits)
                    metrics = telemetry(endpoint)
                    assert metrics["decode_errors"] == 0
                    assert len(list(layers.glob("upper-*"))) == len(list(layers.glob("work-*"))) == len(trees)
                    assert not any(p.is_file() for p in layers.rglob("*"))
                assert not any(p.is_file() for p in layers.rglob("*"))
            assert not os.path.ismount(lower) and all(not os.path.ismount(t / "target") for t in trees)
            report["arms"]["checkpoint"] = {"capacity": capacity.capacity(patched, root),
                "verified": count, "git_status_clean": len(trees), "fuse": metrics,
                "upper_regular_files": 0, "upper_logical_file_bytes": 0,
                "upper_dirs": len(list(layers.glob("upper-*"))), "work_dirs": len(list(layers.glob("work-*"))),
                "archive_bytes": archive.stat().st_size, "sidecar_bytes": sidecar.stat().st_size}
            print("checkpoint", report["arms"]["checkpoint"], flush=True)
        assert sha(args.archive) == BASE
        report["source_archive_unchanged"] = True
        report["state"] = "complete"
    except BaseException as exc:
        report["state"] = "failed"
        report["error_type"] = type(exc).__name__
        raise
    finally:
        save()


if __name__ == "__main__":
    main()
