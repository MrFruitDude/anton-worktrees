"""Per-profile APFS allocation and I/O accounting for the packaged T3 harness."""

import os
import resource
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
from device_io import delta, flush, run
from volume import attach, capacity, counters


def cpu():
    rows = [
        resource.getrusage(w) for w in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)
    ]
    return sum(r.ru_utime + r.ru_stime for r in rows)


@contextmanager
def image_profile():
    # A short absolute mount path also leaves room for T3's Unix sockets.
    base = Path(tempfile.mkdtemp(prefix="ant-", dir="/private/tmp"))
    image, mount = base / "disk.sparseimage", base / "m"
    mount.mkdir()
    try:
        run(
            "hdiutil",
            "create",
            "-quiet",
            "-size",
            "3g",
            "-type",
            "SPARSE",
            "-fs",
            "APFS",
            image,
        )
        attach(image, mount)
        (mount / ".metadata_never_index").touch()
        flush(mount, False)
        run("diskutil", "eject", mount)
        dev = attach(image, mount)
        empty = capacity(mount)
        before = counters(dev)
        start_cpu = cpu()
        root = mount / "trial"
        root.mkdir()
        for name in (
            "xdg_config_home",
            "xdg_cache_home",
            "xdg_state_home",
            "xdg_data_home",
        ):
            (base / name).mkdir()
            (root / name).symlink_to(base / name, target_is_directory=True)
        trace = base / "events.jsonl"
        trace.touch()
        (root / "events.jsonl").symlink_to(trace)

        def sample(arm):
            if arm == "anton":
                (marker,) = (root / "anton").rglob("index.sha256")
                assert (marker.parent / "tree").stat().st_flags & 2, (
                    "missing sealed seed"
                )
            elif arm == "builtin":
                assert list(
                    (root / "profile/caches/worktree-checkouts").glob("*/*/files")
                )
            flush(mount, False)
            io = delta(before, counters(dev))
            cpu_seconds = cpu() - start_cpu
            trace_bytes = (root / "events.jsonl").stat().st_size
            # The server and Git monitors have stopped. All trees, the seed
            # and the private T3 home still exist for the remounted measurement.
            run("diskutil", "eject", mount)
            attach(image, mount)
            final = capacity(mount)
            return {
                "empty_bytes": empty,
                "final_bytes": final,
                "growth_bytes": final - empty,
                "device_io": io,
                "waited_cpu_s": cpu_seconds,
                "trace_bytes": trace_bytes,
            }

        yield root, sample
    finally:
        if os.path.ismount(mount):
            run("diskutil", "eject", mount)
        if not os.path.ismount(mount):
            shutil.rmtree(base)
