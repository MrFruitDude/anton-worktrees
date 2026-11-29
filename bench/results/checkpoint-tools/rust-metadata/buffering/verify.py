"""Compare native Rust base metadata capture buffer sizes on a fixed corpus."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
CHUNKS = HERE.parents[3] / "cargo-outputs" / "mixed" / "chunks"
sys.path.insert(0, str(CHUNKS / "metadata"))
import capture

BASELINE = "416143925384a95ff3c90f1fb55e6f59895ab26ac25c53479425722df4685131"
ORDERS = (("8-kib", "256-kib"), ("256-kib", "8-kib"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def proc_io(pid):
    try:
        content = Path(f"/proc/{pid}/io").read_text()
    except OSError as exc:
        return None, exc.errno
    values = {}
    for line in content.splitlines():
        key, value = line.split(":", maxsplit=1)
        values[key] = int(value)
    assert {"rchar", "syscr", "read_bytes", "wchar", "syscw", "write_bytes"} <= values.keys()
    return values, None


def measure(binary, archive, sidecar, roots):
    command = [binary, "capture-base-metadata", archive, sidecar, *roots]
    with tempfile.TemporaryFile(dir=sidecar.parent) as stdout, tempfile.TemporaryFile(dir=sidecar.parent) as stderr:
        start = time.perf_counter_ns()
        child = subprocess.Popen(command, stdout=stdout, stderr=stderr)
        pending = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        elapsed = (time.perf_counter_ns() - start) / 1e9
        try:
            assert pending.si_pid == child.pid
            io, unavailable = proc_io(child.pid)
        finally:
            _, status, resources = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
        stderr.seek(0)
        assert child.returncode == 0, stderr.read().decode()
        stdout.seek(0)
        emitted = json.load(stdout)
    assert emitted["files"] == 1480 and emitted["directories"] == 56
    info = sidecar.stat()
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert info.st_uid == os.geteuid() and info.st_gid == os.getegid() and info.st_size == 15448
    return dict(wall_s=elapsed, user_cpu_s=resources.ru_utime, system_cpu_s=resources.ru_stime,
                process_cpu_s=resources.ru_utime + resources.ru_stime,
                proc_io=io, proc_io_unavailable_errno=unavailable,
                max_rss_kib=resources.ru_maxrss, sidecar_sha256=digest(sidecar),
                sidecar_bytes=info.st_size, file_rows=emitted["files"], directory_rows=emitted["directories"],
                sidecar_mode="0600", owned_by_caller=True)


def summary(pairs):
    metrics = ("wall_s", "process_cpu_s", "system_cpu_s", "user_cpu_s",
               "proc_io.syscr", "proc_io.rchar", "proc_io.read_bytes")

    def field(row, metric):
        if "." in metric:
            metric = metric.split(".", 1)[1]
            return row["proc_io"].get(metric) if row["proc_io"] is not None else None
        return row[metric]

    out = {}
    for metric in metrics:
        keyed = [{row["method"]: field(row, metric) for row in pair} for pair in pairs]
        if any(value is None for values in keyed for value in values.values()):
            out[metric] = None
            continue
        old = [values["8-kib"] for values in keyed]
        new = [values["256-kib"] for values in keyed]
        delta = [current - baseline for (baseline, current) in zip(old, new, strict=True)]
        out[metric] = dict(baseline_median=statistics.median(old),
                           candidate_median=statistics.median(new), paired_candidate_minus_baseline=delta,
                           paired_median_delta=statistics.median(delta))
    return out


def qualify(args, scratch):
    raw = args.inventory.read_bytes()
    inventory = json.loads(raw)
    roots = [group["root"] for group in inventory["groups"]]
    assert len(roots) == 12 and sum(len(group["files"]) for group in inventory["groups"]) == 1480
    binaries = {"8-kib": args.baseline, "256-kib": args.candidate}
    binary_hashes = {name: digest(file) for name, file in binaries.items()}
    assert binary_hashes["8-kib"] == BASELINE and binary_hashes["256-kib"] != BASELINE
    archive_sha256 = digest(args.archive)
    inventory_sha256 = hashlib.sha256(raw).hexdigest()
    samples, outputs = [], []
    for number, order in enumerate(ORDERS, 1):
        pair = []
        for label in order:
            out = scratch / f"pair-{number}-{label}.side"
            row = measure(binaries[label], args.archive, out, roots)
            print(f"pair {number} {label}: {row['wall_s']:.3f}s", flush=True)
            pair.append(row | {"method": label})
            outputs.append(out)
        samples.append(pair)

    # Extract all metadata independently after timing without re-reading file content.
    dirs, files, coverage = capture.capture(inventory)
    assert not coverage["rejected_file_paths"] and len(dirs) == 56 and len(files) == 1480
    independent = scratch / "reference.side"
    capture.emit(independent, bytes.fromhex(archive_sha256), dirs, files)
    reference = independent.read_bytes()
    assert all(file.read_bytes() == reference for file in outputs)
    assert digest(args.archive) == archive_sha256 and digest(args.inventory) == inventory_sha256
    assert {name: digest(file) for name, file in binaries.items()} == binary_hashes
    return dict(archive_sha256=archive_sha256, inventory_sha256=inventory_sha256,
                binary_sha256=binary_hashes, independent_metadata_rows=len(files) + len(dirs),
                independently_verified_attributes=["mode", "mtime_ns", "owner", "group"], capture_matches_reference=True,
                archive_unchanged=True, inventory_unchanged=True, independently_emitted_sha256=digest(independent),
                order=ORDERS, samples=samples, summary=summary(samples))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "inventory", "baseline", "candidate", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve(strict=name != "output"))
    if args.output.exists():
        parser.error("choose a new output")
    with tempfile.TemporaryDirectory(prefix="anton-metadata-buffer-", dir=args.scratch) as folder:
        scratch = Path(folder)
        result = qualify(args, scratch)
    assert not scratch.exists()
    result.update(kernel=os.uname().release, runner_sha256=digest(Path(__file__)),
                  independent_capture_sha256=digest(Path(capture.__file__)), scratch_removed=True,
                  output_filesystem=subprocess.check_output(["findmnt", "-nT", args.scratch, "-o", "FSTYPE"],
                                                            text=True, timeout=5).strip())
    with args.output.open("x") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
