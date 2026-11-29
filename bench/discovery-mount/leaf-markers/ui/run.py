"""Measure packaged T3 thread opens with and without Anton background discovery."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import tarfile
import tempfile
from unittest.mock import patch

BENCH = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BENCH / "results/t3-linux-5399/harness"))
import qualify

VERSION = "0.1.14-nightly.20261129.5452"
PACKAGE = f"t3-{VERSION}-linux-x64"
ARCHIVE_SHA256 = "228bef377e7a73cba9fbf631646eef3b923149a002e9df2b6fef19c673020f87"
ANTON_SHA256 = "104625b60bc905a270a11be64ef2d4fe6c013d1e3625100eef1956415334d490"
ORDERS = (("stock", "anton"), ("anton", "stock"))
WARM_ROUNDS = 36


def verify_package(archive, t3):
    assert qualify.sha(archive) == ARCHIVE_SHA256
    with tarfile.open(archive, "r|gz") as package:
        member = next(entry for entry in package if entry.name == f"{PACKAGE}/t3")
        assert member.isfile()
        with package.extractfile(member) as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
    assert qualify.sha(t3) == digest
    assert qualify.output(t3, "--version") == f"t3 v{VERSION}"
    return digest


def trial(root, t3, anton):
    native_output = qualify.output
    browser = qualify.browser
    discovery = {}
    repo = root / "fixture"
    state = root / "state"

    def output(*command, **kwargs):
        if anton is None or command[0] != anton:
            return native_output(*command, **kwargs)
        if command[1] == "register":
            # The older harness registers before creating worktrees. Defer
            # configuration until their actual T3-chosen parent exists.
            assert command[2] == repo
            return ""
        if command[1] != "maintain" or discovery:
            return native_output(*command, **kwargs)

        env = kwargs["env"]
        assert Path(env["STRATA_HOME"]) == state
        rows = native_output("/usr/bin/git", "-C", repo, "worktree", "list",
                             "--porcelain", env=env).splitlines()
        linked = [Path(row[9:]) for row in rows if row.startswith("worktree ")
                  and Path(row[9:]) != repo]
        assert len(linked) == 4 and all((tree / ".git").is_file() for tree in linked)
        parent, = {tree.parent for tree in linked}
        assert parent.is_relative_to(root / "profile")
        watched = (repo, parent)
        for directory in watched:
            native_output(anton, "watch", directory, env=env)
        before = json.loads(native_output(anton, "status", env=env))
        assert before["registered"] == {} and before["excluded"] == []
        assert set(before["trusted_roots"]) == set(map(str, watched))
        result = native_output(*command, **kwargs)
        after = json.loads(native_output(anton, "status", env=env))
        assert after["registered"] == {str(repo / ".git"): str(repo)}
        cursor = json.loads((state / "discovery.json").read_text())
        assert set(cursor["scans"]) == set(map(str, watched))
        assert all(scan.get("rescan_at") and "stack" not in scan
                   for scan in cursor["scans"].values())
        discovery.update(
            trusted_roots=[str(directory.relative_to(root)) for directory in watched],
            linked_checkouts=len(linked),
            registered_before=0,
            registered_after=1,
            discovery_sweep_complete=True,
        )
        return result

    def repeated_browser(args, root, env, url, token, _historical_rounds):
        return browser(args, root, env, url, token, WARM_ROUNDS)

    with patch.object(qualify, "output", output), patch.object(qualify, "browser", repeated_browser):
        result = qualify.trial(root, t3, anton)
    if anton:
        assert discovery
        result["discovery"] = discovery
    assert result["server_version"] == VERSION
    assert result["thread_open"]["cold_route_count"] == 4
    assert result["thread_open"]["warm_route_count"] == WARM_ROUNDS
    assert result["thread_open"]["rendered_markers_and_routes_verified"]
    assert all(row["native_git_worktree_add"] == 1 for row in result["creates"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "archive", "anton", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    t3, archive, anton, scratch = (
        path.resolve(strict=True) for path in (args.t3, args.archive, args.anton, args.scratch)
    )
    output = qualify.output
    assert platform.machine() == "x86_64"
    assert output("findmnt", "-T", scratch, "-no", "FSTYPE") == "btrfs"
    assert qualify.sha(anton) == ANTON_SHA256
    t3_sha = verify_package(archive, t3)
    record = dict(
        status="RUNNING", filesystem="Btrfs", architecture=platform.machine(),
        kernel=platform.release(), logical_cpus=os.cpu_count(),
        git=output("/usr/bin/git", "--version"), node=output("/usr/bin/node", "--version"),
        chromium=output("/usr/bin/chromium", "--version"),
        chromedriver=output("/usr/bin/chromedriver", "--version").split(" (")[0],
        t3_version=VERSION, t3_archive_sha256=ARCHIVE_SHA256,
        t3_sha256=t3_sha, anton_sha256=ANTON_SHA256,
        orders=ORDERS, warm_rounds=WARM_ROUNDS, profiles=[],
    )

    def checkpoint():
        temp = args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(record, indent=2) + "\n")
        temp.replace(args.output)

    checkpoint()
    for block, order in enumerate(ORDERS, start=1):
        for position, route in enumerate(order, start=1):
            print(f"Block {block}, {route}: starting", flush=True)
            with tempfile.TemporaryDirectory(prefix="t3-ui-", dir=scratch) as directory:
                load_before = os.getloadavg()
                row = trial(Path(directory), t3, anton if route == "anton" else None)
                row.update(block=block, position=position, route=route,
                           load_before=load_before, load_after=os.getloadavg())
                record["profiles"].append(row)
                checkpoint()
                median = statistics.median(row["thread_open"]["warm_ms"])
                print(f"Block {block}, {route}: {WARM_ROUNDS} revisits, {median:.1f} ms median",
                      flush=True)
    assert qualify.sha(t3) == t3_sha and qualify.sha(anton) == ANTON_SHA256
    record["status"] = "COMPLETE"
    checkpoint()


if __name__ == "__main__":
    main()
