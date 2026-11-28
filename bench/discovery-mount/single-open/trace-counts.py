"""Count worker syscalls in one full discovery sweep per arm on the original fixture shape."""
import importlib.util
import json
from pathlib import Path
import shlex
import tempfile

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("discovery_mount_measure", HERE.parent / "measure.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)

with tempfile.TemporaryDirectory(dir=HERE, prefix="trace-discovery-") as temp:
    root = Path(temp)
    watch = root / "trees"
    for i in range(16):
        for j in range(16):
            (watch / str(i) / str(j)).mkdir(parents=True)
    result = {}
    for arm in ("baseline", "candidate"):
        destination = HERE / f"syscalls-{arm}.jsonl"
        destination.unlink(missing_ok=True)
        wrapper = root / f"wrapper-{arm}"
        launch = shlex.join([str(HERE / "syscalls"), str(destination), str(HERE / arm)])
        direct = shlex.join([str(HERE / arm)])
        wrapper.write_text(f'#!/bin/sh\nif [ "$1" = maintain ]; then exec {launch} "$@"; fi\nexec {direct} "$@"\n')
        wrapper.chmod(0o700)
        measured = bench.measure(root, root / f"state-{arm}", watch, wrapper)
        rows = [json.loads(line) for line in destination.read_text().splitlines()]
        assert len(rows) == measured["passes"]
        result[arm] = {"passes": measured["passes"], **{k:sum(row[k] for row in rows) for k in rows[0]}}
print(json.dumps(result, indent=2))
