"""Measure a real captured T3 cache index and directory manifest on private APFS images."""

import argparse
import ctypes
import itertools
import resource
import hashlib
import json
import os
from pathlib import Path
import plistlib
import stat
import tempfile
import time

from device_io import delta, flush, mac_stats, run

NAMES = ("index", "directories")


def capacity(mount):
    info = plistlib.loads(run("diskutil", "info", "-plist", mount))
    ref = info["APFSContainerReference"]
    disks = plistlib.loads(run("diskutil", "apfs", "list", "-plist", ref))
    (container,) = [c for c in disks["Containers"] if c["ContainerReference"] == ref]
    return container["CapacityCeiling"] - container["CapacityFree"]


def attach(image, mount):
    info = plistlib.loads(
        run(
            "hdiutil",
            "attach",
            "-nobrowse",
            "-owners",
            "on",
            "-mountpoint",
            mount,
            "-plist",
            image,
        )
    )
    import re

    return next(
        Path(s["dev-entry"]).name
        for s in info["system-entities"]
        if re.fullmatch(r"/dev/disk\d+", s.get("dev-entry", ""))
    )


def counters(device):
    return mac_stats(
        plistlib.loads(run("ioreg", "-l", "-r", "-c", "IOBlockStorageDriver", "-a")),
        device,
    )


def read_pair(folder, hashes):
    start = time.perf_counter_ns()
    contents = [(folder / n).read_bytes() for n in NAMES]
    elapsed = (time.perf_counter_ns() - start) / 1e6
    assert [hashlib.sha256(b).hexdigest() for b in contents] == hashes
    return elapsed


def cpu():
    rows = [
        resource.getrusage(who)
        for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)
    ]
    return sum(r.ru_utime + r.ru_stime for r in rows) * 1000


def trial(root, src, hashes, arm, writer=None):
    image, mount = root / "volume.sparseimage", root / "volume"
    mount.mkdir()
    run(
        "hdiutil",
        "create",
        "-quiet",
        "-size",
        "256m",
        "-fs",
        "APFS",
        "-type",
        "SPARSE",
        image,
    )
    # Use a remounted empty baseline to account for durable APFS metadata.
    dev = attach(image, mount)
    try:
        (mount / "entry").mkdir()
        flush(mount, False)
    finally:
        run("diskutil", "eject", mount)
    dev = attach(image, mount)
    try:
        empty = capacity(mount)
        before = counters(dev)
        folder = mount / "entry"
        cpu_start, create_start = cpu(), time.perf_counter_ns()
        for n in NAMES:
            if arm == "direct":
                data = (src / n).read_bytes()
                code = writer(
                    os.fsencode(folder / n),
                    data,
                    len(data),
                    stat.S_IMODE((src / n).stat().st_mode),
                )
                assert code == 0, (n, code)
                continue
            with (folder / n).open("xb") as output:
                output.write((src / n).read_bytes())
            os.chmod(folder / n, stat.S_IMODE((src / n).stat().st_mode))
        start = time.perf_counter_ns()
        if arm == "compressed":
            for n in NAMES:
                new = folder / (n + ".new")
                run("/usr/bin/ditto", "--noclone", "--hfsCompression", folder / n, new)
                assert (
                    hashlib.sha256(new.read_bytes()).hexdigest()
                    == hashes[NAMES.index(n)]
                )
                assert stat.S_IMODE(new.stat().st_mode) == stat.S_IMODE(
                    (src / n).stat().st_mode
                )
                os.replace(new, folder / n)
        transcode_ms = (time.perf_counter_ns() - start) / 1e6
        create_ms = (time.perf_counter_ns() - create_start) / 1e6
        create_cpu_ms = cpu() - cpu_start
        flush(mount, False)
        write_phase = delta(before, counters(dev))
    finally:
        run("diskutil", "eject", mount)
    dev = attach(image, mount)
    try:
        final = capacity(mount)
        folder = mount / "entry"
        before = counters(dev)
        first = read_pair(folder, hashes)
        read_phase = delta(before, counters(dev))
        assert not list(folder.glob("*.new"))
        warm = [read_pair(folder, hashes) for _ in range(9)]
        files = {
            n: dict(
                size=(folder / n).stat().st_size,
                mode=stat.S_IMODE((folder / n).stat().st_mode),
                compressed=bool((folder / n).stat().st_flags & 0x20),
            )
            for n in NAMES
        }
        return dict(
            arm=arm,
            delta_bytes=final - empty,
            empty=empty,
            final=final,
            files=files,
            transcode_ms=transcode_ms,
            create_ms=create_ms,
            create_cpu_ms=create_cpu_ms,
            first_read_ms=first,
            warm_read_ms=warm,
            write_phase=write_phase,
            first_read_io=read_phase,
        )
    finally:
        run("diskutil", "eject", mount)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for n in ("source", "scratch", "output"):
        p.add_argument("--" + n, type=Path, required=True)
    p.add_argument("--library", type=Path)
    a = p.parse_args()
    hashes = [hashlib.sha256((a.source / n).read_bytes()).hexdigest() for n in NAMES]
    assert (a.source / "index").read_bytes()[:4] == b"DIRC"
    out = dict(state="RUNNING", source=dict(zip(NAMES, hashes)), trials=[])
    writer = None
    orders = [("plain", "compressed"), ("compressed", "plain")] * 2
    if a.library:
        writer = ctypes.CDLL(str(a.library.resolve())).anton_write_meta
        writer.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
        ]
        writer.restype = ctypes.c_int
        orders = list(itertools.permutations(("plain", "compressed", "direct")))
    for pair, order in enumerate(orders):
        for arm in order:
            with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
                row = trial(Path(tmp).resolve(), a.source, hashes, arm, writer)
            out["trials"].append(dict(pair=pair, **row))
            a.output.write_text(json.dumps(out, indent=2) + "\n")
            print(pair, arm, row["delta_bytes"], row["files"], flush=True)
    out["state"] = "COMPLETE"
    a.output.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
