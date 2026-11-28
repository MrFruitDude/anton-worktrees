"""Read real checkout files through the ordinary filesystem interface."""
import hashlib
import os
import time


def read_files(root, plan, sample_latency=False):
    digest = hashlib.sha256()
    sizes = 0
    latency = []
    for name, offset, limit in plan:
        start = time.perf_counter_ns() if sample_latency else 0
        with (root / name).open("rb", buffering=0) as handle:
            data = handle.read() if limit is None else os.pread(handle.fileno(), limit, offset)
        if sample_latency:
            latency.append(time.perf_counter_ns() - start)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
        sizes += len(data)
    return sizes, digest.hexdigest(), latency


def measure_reads(source, checkout, image, probe):
    names = sorted(p.relative_to(source) for p in source.rglob("*.ts"))
    sample = sorted(names, key=lambda n: hashlib.sha256(os.fsencode(n)).digest())[:64]
    plans = {
        "partial": [(n, max(0, ((source / n).stat().st_size - 4096) // 2), 4096) for n in sample],
        "full": [(n, 0, None) for n in names],
    }
    rows = {}
    for key, plan in plans.items():
        expected = read_files(source, plan)[:2]
        image.sample()
        trials = []
        for i in range(5):
            before = probe.counters(image.mount)
            wall = time.perf_counter_ns()
            cpu = time.process_time_ns()
            count, checksum, latency = read_files(checkout, plan, key == "partial")
            cpu_ns = time.process_time_ns() - cpu
            wall_ns = time.perf_counter_ns() - wall
            after = probe.counters(image.mount)
            if (count, checksum) != expected:
                raise ValueError(f"checkout differs from source on {key} read")
            trials.append(dict(pass_number=i + 1, wall_ns=wall_ns, process_cpu_ns=cpu_ns,
                               device=probe.delta(before, after), open_read_close_ns=latency))
        rows[key] = dict(files=len(plan), bytes=expected[0], sha256=expected[1], trials=trials)
    return rows
