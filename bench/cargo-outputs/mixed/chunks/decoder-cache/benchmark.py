"""Paired actual FUSE reads with immutable Rust decoder cache on or off."""
import argparse
from collections import defaultdict
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import resource
import socket
import statistics
import struct
import subprocess
import tempfile
import time

MIB = 1 << 20
READ = 128 << 10
ORDERS = ((0, 16), (16, 0))


def load_archive(path):
    with path.open("rb") as archive:
        archive.seek(-24, os.SEEK_END)
        index, _, magic = struct.unpack("<QQ8s", archive.read(24))
        assert magic == b"ANTLAB03"
        archive.seek(index)
        return json.loads(archive.read()[:-24])


def read(path, offset, length):
    fd = os.open(path, os.O_RDONLY)
    try:
        chunks = []
        done = 0
        while done < length:
            part = os.pread(fd, min(length - done, READ), offset + done)
            if not part:
                raise RuntimeError("short read")
            chunks.append(part)
            done += len(part)
        return b"".join(chunks)
    finally:
        os.close(fd)


def choose(index, inventory):
    groups = defaultdict(list)
    for item in index["items"]:
        if 4 * MIB <= item["bytes"] <= 8 * MIB:
            groups[item["recipe"]].append(item)
    shared = max(groups.values(), key=lambda items: (len(items), items[0]["bytes"]))
    assert len(shared) > 3
    assert len({row["path"] for row in shared}) == len(shared)

    def source(item):
        tree, path = item["path"].split("/", 1)
        assert tree.startswith("tree-")
        return Path(inventory["groups"][int(tree[5:])]["root"]) / path

    def request(row, offset, length, expected=None):
        native = source(row)
        content = read(native, offset, length) if expected is None else expected
        return {"path": row["path"], "native": native, "offset": offset, "length": length, "expected": content}

    first = shared[0]
    sample = request(first, 0, first["bytes"])
    assert hashlib.sha256(sample["expected"]).hexdigest() == first["sha256"]
    repeated = [request(item, 0, item["bytes"], sample["expected"]) for item in shared]
    used, disjoint, decoded = set(), [], 0
    for item in index["items"]:
        offset = 0
        for identity in index["recipes"][item["recipe"]]:
            block = index["chunks"][identity]
            required = {identity} | ({block["b"]} if "b" in block else set())
            length = block["raw"]
            if 512 <= length <= 64 * 1024 and required.isdisjoint(used):
                used.update(required)
                disjoint.append(request(item, offset, length))
                decoded += sum(index["chunks"][key]["raw"] for key in required)
                if decoded > 21 * MIB:
                    break
            offset += length
        if decoded > 21 * MIB:
            break
    assert decoded > 16 * MIB
    return repeated, disjoint, {"shared_paths": len(repeated), "shared_file_bytes": first["bytes"],
                                "unique_reads": len(disjoint), "unique_decoded_bytes": decoded,
                                "unique_selected_blocks_including_donors": len(used)}


def telemetry(endpoint):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(str(endpoint))
        return json.loads(client.makefile().readline())


def resources(pid):
    proc = Path(f"/proc/{pid}")
    fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
    status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
    return {"cpu_ms": (int(fields[11]) + int(fields[12])) * 1000.0 / os.sysconf("SC_CLK_TCK"),
            "rss_kib": int(status["VmRSS"].split()[0]), "hwm_kib": int(status["VmHWM"].split()[0])}


@contextmanager
def mount(binary, archive, directory, cap, direct):
    target = directory / "mount"
    target.mkdir()
    endpoint = directory / "telemetry"
    argv = [binary, archive, target, endpoint, "--cache-mib", str(cap)]
    if direct:
        argv.append("--direct")
    with (directory / "mount.log").open("wb") as log:
        child = subprocess.Popen(argv, stdout=log, stderr=log)
        try:
            until = time.monotonic() + 15
            while not target.is_mount():
                if child.poll() is not None or time.monotonic() > until:
                    raise RuntimeError((directory / "mount.log").read_text())
                time.sleep(.025)
            yield target, endpoint, child.pid
        finally:
            if target.is_mount():
                subprocess.run(["umount", target], check=True, timeout=10)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def workload(rows, root):
    times = []
    started = resource.getrusage(resource.RUSAGE_SELF)
    for row in rows:
        path = row["native"] if root is None else root / row["path"]
        t = time.monotonic_ns()
        actual = read(path, row["offset"], row["length"])
        times.append(time.monotonic_ns() - t)
        assert actual == row["expected"], row["path"]
    stopped = resource.getrusage(resource.RUSAGE_SELF)
    return {"paths_or_requests": len(rows), "bytes_verified": sum(r["length"] for r in rows),
            "read_wall_ms_total": sum(times) / 1e6, "p50_ms": statistics.median(times) / 1e6,
            "p95_ms": sorted(times)[math.ceil(.95 * len(times)) - 1] / 1e6,
            "client_cpu_ms_with_checks": ((stopped.ru_utime - started.ru_utime)
                                          + (stopped.ru_stime - started.ru_stime)) * 1000}


def arm(args, scratch, rows, cap, direct, second_pass):
    counters = ["cache_charge", "cache_payload", "peak_charge"]
    with tempfile.TemporaryDirectory(prefix="dc-", dir=scratch) as temp:
        with mount(args.binary, args.archive, Path(temp), cap, direct) as (root, endpoint, pid):
            observations = []
            for _ in range(2 if second_pass else 1):
                before = telemetry(endpoint)
                pre = resources(pid)
                reads = workload(rows, root)
                post = resources(pid)
                after = telemetry(endpoint)
                assert after["decode_errors"] == before["decode_errors"] == 0
                assert after["cache_payload"] <= after["cache_charge"] <= after["peak_charge"] <= cap * MIB
                delta = {key: after[key] - value for key, value in before.items() if key not in counters}
                observations.append({"counters": dict(delta, **{key: after[key] for key in counters}),
                                     "daemon_cpu_ms": post["cpu_ms"] - pre["cpu_ms"],
                                     "daemon_rss_before_kib": pre["rss_kib"],
                                     "daemon_rss_after_kib": post["rss_kib"],
                                     "daemon_peak_rss_kib": post["hwm_kib"], **reads})
            return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "archive", "inventory", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    assert os.environ["ANTON_DECODER_PARENT_NS"] != os.readlink("/proc/self/ns/mnt")
    repeat, disjoint, fixture = choose(load_archive(args.archive), json.loads(args.inventory.read_text()))
    result = {"state": "running", "fixture": fixture, "runs": [],
              "kernel": os.uname().release, "order": ORDERS,
              "archive_sha256": hashlib.file_digest(args.archive.open("rb"), "sha256").hexdigest()}

    def save():
        args.output.write_text(json.dumps(result, indent=2) + "\n")

    save()
    # Unix socket paths are deliberately short. Only these mounts are torn down.
    with tempfile.TemporaryDirectory(prefix="adc-", dir="/tmp") as scratch:
        for variant, rows, direct, second_pass in (
            ("reuse_direct", repeat, True, False), ("disjoint_direct", disjoint, True, False),
            ("reuse_buffered", repeat, False, True)
        ):
            result.setdefault("native", {})[variant] = workload(rows, None)
            for block, order in enumerate(ORDERS, 1):
                for cap in order:
                    observed = arm(args, scratch, rows, cap, direct, second_pass)
                    if variant == "disjoint_direct":
                        assert observed[0]["counters"]["block_hits"] == 0
                        if cap:
                            assert observed[0]["counters"]["evictions"] > 0
                    if variant == "reuse_direct" and cap:
                        assert observed[0]["counters"]["block_hits"] > 0
                        assert observed[0]["counters"]["donor_hits"] > 0
                    result["runs"].append({"variant": variant, "block": block, "cache_mib": cap,
                                           "passes": observed})
                    save()
                    print(variant, block, cap, observed[0]["read_wall_ms_total"], flush=True)
    result["state"] = "complete"
    save()


if __name__ == "__main__":
    main()
