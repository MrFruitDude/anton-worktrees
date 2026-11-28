"""Repeat the shared-seed experiment on native Btrfs with zstd:3."""
import fcntl
from pathlib import Path
import struct

import shared_seed


base = shared_seed.base
FIEMAP = 0xC020660B
ENCODED = 0x8


def inspect_extents(path):
    req = bytearray(32 + 56 * 32)
    struct.pack_into("=QQIIII", req, 0, 0, (1 << 64) - 1, 1, 0, 32, 0)
    with path.open("rb") as fd:
        fcntl.ioctl(fd, FIEMAP, req, True)
    count, = struct.unpack_from("=I", req, 20)
    assert 0 < count < 32, count
    extents = [struct.unpack_from("=QQQ16xI", req, 32 + i * 56) for i in range(count)]
    assert extents[-1][3] & 1 and all(e[1] and not e[3] & ~0x2009 for e in extents)
    return extents


def mapped_extents(path):
    return [extent[:3] for extent in inspect_extents(path)]


def run():
    mount = base.vm.mount

    def mount_zstd(source, target, fs, flags=0, options=None):
        if fs == "btrfs":
            assert options is None and Path(target) == base.ROOT
            options = b"compress=zstd:3"
        return mount(source, target, fs, flags, options)

    def cmd(*args, raw=False, stage=None, stdin=None, env=None):
        process = base.subprocess.run(args, env=env or base.helper.ENV, input=stdin,
                                      capture_output=True, timeout=240)
        if process.returncode:
            detail = process.stderr.decode("utf-8", "replace")[-1600:]
            raise RuntimeError((str(args[0]), stage, process.returncode, detail))
        return process.stdout if raw else process.stdout.decode().strip()

    base.vm.mount = mount_zstd
    base.helper.cmd = cmd
    base.helper.mappings = mapped_extents
    # The shared seed hook only runs for the snapshot arm.
    row = base.run() if Path("/stock-zstd").is_file() else shared_seed.run()
    mount_record, = [
        line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()
        if line.split()[4] == str(base.ROOT)
    ]
    assert "compress=zstd:3" in mount_record[-1].split(",")
    observations = []
    for witness in row["unchanged_extent_samples"]:
        path = witness["path"]
        sample = [base.ROOT / "source" / path]
        if row["arm"] == "snapshot":
            sample.append(base.ROOT / "seed" / path)
        # The native removal check has already removed the last target.
        sample.extend(base.corpus.worktree_path(base.ROOT, i) / path
                      for i in range(len(row["revision_sample"]) - 1))
        encoded_files = sum(any(extent[3] & ENCODED for extent in inspect_extents(file))
                            for file in sample)
        observations.append({"path": path, "files_sampled": len(sample), "encoded_files": encoded_files})
    assert sum(record["encoded_files"] for record in observations) > 0
    row["compression"] = {"mount_option": "compress=zstd:3", "fiemap_samples": observations,
                          "native_command_timeout_seconds": 240}
    return row


if __name__ == "__main__":
    try:
        print("RESULT " + base.json.dumps(run()), flush=True)
    except BaseException:
        base.traceback.print_exc()
    finally:
        base.vm.LIB.reboot(0x4321fedc)
