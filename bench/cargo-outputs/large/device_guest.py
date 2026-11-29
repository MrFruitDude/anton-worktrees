"""Networkless guest workload using independent copies of real Cargo artifacts."""

import hashlib
import json
import os
import shutil
import subprocess
import traceback
from collections import Counter
from pathlib import Path

import cargo_device as dev


def check(*args, env, cwd=None):
    return subprocess.run(
        args, env=env, cwd=cwd, text=True, capture_output=True, check=True, timeout=30
    ).stdout.strip()


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def run():
    assert os.getpid() == 1
    dev.mount("proc", "/proc", "proc")
    dev.mount("sysfs", "/sys", "sysfs")
    if not Path(dev.DISK).exists():
        dev.mount("devtmpfs", "/dev", "devtmpfs")
    params = dict(
        v.split("=", 1) for v in Path("/proc/cmdline").read_text().split() if "=" in v
    )
    arm = params["arm"]
    assert (
        arm in ("stock", "control", "candidate", "eager", "resident")
        and params["root"] == "/dev/vda"
    )
    dev.device_mount()
    dev.remount()
    empty = dev.capacity()
    start = dev.status()
    files = json.loads(Path("/files.json").read_text())
    repo = dev.ROOT / "source"
    count = int(params.get("trees", "4"))
    assert count in (4, 12)
    roots = [repo] + [dev.ROOT / f"tree-{i}" for i in range(1, count)]
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp",
        "STRATA_HOME": str(dev.ROOT / "state"),
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def cmd(*args):
        return check(*args, env=env)

    cmd("git", "init", "-q", "-b", "main", repo)
    (repo / ".gitignore").write_text("/target/\n")
    cmd("git", "-C", repo, "add", ".")
    cmd(
        "git",
        "-C",
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=x@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )
    for root in roots[1:]:
        cmd("git", "-C", repo, "worktree", "add", "-q", "--detach", root)
    for row in files:
        rel = Path(
            row.get("relative", Path("target") / row["profile"] / "deps" / row["name"])
        )
        assert rel.parts[:2] == ("target", row["profile"]) and rel.name == row["name"]
        assert row["profile"] in ("debug", "release") and ".." not in rel.parts
        row["rel"] = str(rel)
        for root in roots:
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with (
                (Path("/artifacts") / row["profile"] / row["name"]).open("rb") as src,
                target.open("xb") as dst,
            ):
                shutil.copyfileobj(src, dst)
    worker = f"/usr/bin/{arm}" if arm != "stock" else None
    if arm == "eager":
        worker = "/usr/bin/candidate"
    if arm == "resident":
        worker = "/usr/bin/control"
    resident_only = arm == "resident" or (
        arm == "candidate" and params["policy"] == "resident"
    )
    enable = {"STRATA_CARGO_OUTPUTS": "1"}
    if resident_only:
        enable["STRATA_CARGO_LARGE_RESIDENT_ONLY"] = "1"
    if worker:
        cmd(worker, "register", repo)
    dev.dio.flush(dev.ROOT, True)
    prepared = dev.capacity()
    setup = dev.status()

    def witness():
        result = {}
        for row in files:
            paths = [root / row["rel"] for root in roots]
            maps = [dev.physical(p) for p in paths]
            extent_counts = Counter(extent for parts, _ in maps for extent in parts)
            # Matching encoded extent addresses prove shared logical ranges.
            # Their compressed physical lengths are measured at volume scope.
            shared_extra = sum(
                min(size, row["size"] - offset) * (copies - 1)
                for (offset, _, size), copies in extent_counts.items()
                if copies > 1
            )
            result[row["rel"]] = {
                "shared_extra_logical": shared_extra,
                "distinct_maps": len({m[0] for m in maps}),
                "encoded_files": sum(bool(m[1] & 8) for m in maps),
                "inodes": [p.stat().st_ino for p in paths],
            }
        return result

    initial = witness()
    assert all(
        x["distinct_maps"] == count and len(set(x["inodes"])) == count
        for x in initial.values()
    )
    # Unmount and remount after setup to force dirty fixture data through Btrfs.
    # The first maintenance pass therefore runs with a cold guest page cache.
    if params["cache"] == "cold":
        dev.remount()
    begin = dev.status()
    passes = []
    for _ in range(256):
        if arm == "stock":
            break
        report = json.loads(check(worker, "maintain", env=env | enable))
        outputs = report["cargo_outputs"]
        used = sum(
            r.get(k, 0)
            for r in outputs.values()
            for k in (
                "bytes_submitted",
                "bytes_skipped_verified_pair",
                "bytes_skipped_mapped_shared",
                "large_bytes_skipped_cold",
                "large_bytes_deferred_cache_probe",
            )
        )
        assert used <= 16 << 20 and all(
            r.get("large_max_window_bytes", 0) <= 4 << 20 for r in outputs.values()
        )
        passes.append(
            {
                k: {
                    h: r.get(h, 0)
                    for h in (
                        "bytes_submitted",
                        "bytes_accepted",
                        "bytes_skipped_verified_pair",
                        "bytes_skipped_mapped_shared",
                        "large_bytes_skipped_cold",
                        "large_bytes_deferred_cache_probe",
                        "large_file_bytes_deferred_cold",
                        "large_files_deferred_cold",
                        "ioctl_calls",
                        "limited",
                    )
                }
                for k, r in outputs.items()
            }
        )
        if report["status"] == "idle":
            break
    else:
        raise RuntimeError("maintenance did not finish")
    dev.dio.flush(dev.ROOT, True)
    drained = dev.status()
    dev.remount()
    final = dev.capacity()
    settled = dev.status()
    # Measure consumer-facing first and repeated reads after durable settlement.
    reads = []
    for pass_name in ("first", "repeat"):
        read_start = dev.status()
        verified_bytes = 0
        for row in files:
            for root in roots:
                path = root / row["rel"]
                assert digest(path) == row["sha256"]
                verified_bytes += row["size"]
        read_end = dev.status()
        reads.append(
            {
                "pass_name": pass_name,
                "verified_bytes": verified_bytes,
                "cost": dev.cost(read_start, read_end),
            }
        )
    after = witness()
    accepted = sum(p["bytes_accepted"] for row in passes for p in row.values())
    shares = arm in ("candidate", "eager", "resident") and not (
        resident_only and params["cache"] == "cold"
    )
    if resident_only:
        assert not any(
            p["large_bytes_deferred_cache_probe"]
            for row in passes
            for p in row.values()
        )
        cold = sum(
            p["large_bytes_skipped_cold"] + p["large_file_bytes_deferred_cold"]
            for row in passes
            for p in row.values()
        )
        assert (cold > 0) == (params["cache"] == "cold")
    assert accepted == ((count - 1) * sum(f["size"] for f in files) if shares else 0), (
        accepted,
        passes,
    )
    archives = 0
    for row in files:
        rel = row["rel"]
        assert initial[rel]["inodes"] == after[rel]["inodes"]
        assert initial[rel]["shared_extra_logical"] == 0
        if shares:
            assert after[rel]["shared_extra_logical"] > 0, (rel, after[rel])
        else:
            assert (
                after[rel]["shared_extra_logical"] == 0
                and after[rel]["distinct_maps"] == count
            )
        for root in roots:
            path = root / rel
            assert path.stat().st_nlink == 1 and digest(path) == row["sha256"]
            if path.suffix == ".rlib":
                assert cmd("ar", "t", path)
                archives += 1
        with (roots[-1] / rel).open("r+b") as dst:
            old = dst.read(1)
            dst.seek(0)
            dst.write(bytes([old[0] ^ 1]))
        assert digest(roots[-1] / rel) != row["sha256"] and all(
            digest(r / rel) == row["sha256"] for r in roots[:-1]
        )
    assert all(cmd("git", "-C", r, "status", "--porcelain") == "" for r in roots)
    return {
        "verified": True,
        "worktrees": count,
        "arm": arm,
        "position": int(params["position"]),
        "cold_maintenance": params["cache"] == "cold",
        "initial_maps": initial,
        "final_maps": after,
        "capacity_growth": {k: final[k] - empty[k] for k in final},
        "before_maintenance": prepared,
        "after_maintenance": final,
        "archive_reads": archives,
        "isolated_edits": len(files),
        "kernel": os.uname().release,
        "accepted": accepted,
        "passes": passes,
        "preparation": dev.cost(start, setup),
        "maintenance": dev.cost(begin, drained),
        "consumer_reads": reads,
        "setup_through_remount": dev.cost(start, settled),
    }


if __name__ == "__main__":
    try:
        print("RESULT " + json.dumps(run()), flush=True)
    except BaseException:  # noqa: BLE001  Report every guest failure over the serial port.
        traceback.print_exc()
    finally:
        dev.LIB.reboot(0x4321FEDC)
