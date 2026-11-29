"""Run the checked fixture from the PTY's inherited working directory."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def telemetry(path):
    import socket

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        client.connect(path)
        with client.makefile() as reader:
            return json.loads(reader.readline())


def main(config):
    assert Path.cwd() == Path(config["cwd"])
    root = Path(config["root"])
    relative = Path(config["relative"])
    exe, source = root / "consumer", root / "consumer.rs"
    assert not exe.exists()
    args = [config["rustc"], os.path.relpath(source), "--edition=2021",
            "--extern", f"zerocopy={relative}", "-L", f"dependency={relative.parent}",
            "-o", os.path.relpath(exe)]
    sock = config["socket"]
    before = telemetry(sock) if sock else None
    started = time.monotonic_ns()
    compiler = subprocess.run(args, capture_output=True, timeout=30, check=True)
    compiler_ms = (time.monotonic_ns() - started) / 1e6
    assert not compiler.stdout and not compiler.stderr
    after = telemetry(sock) if sock else None
    started = time.monotonic_ns()
    completed = subprocess.run([exe], capture_output=True, timeout=10, check=True)
    execute_ms = (time.monotonic_ns() - started) / 1e6
    assert completed.stdout == b"98\n" and not completed.stderr
    end = telemetry(sock) if sock else None
    with exe.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    exe.unlink()
    record = dict(compiler_ms=compiler_ms, execute_ms=execute_ms,
                  stdout=completed.stdout.decode(), executable_sha256=digest,
                  compiler_exit_code=compiler.returncode, execute_exit_code=completed.returncode)
    if sock:
        record["compiler_fuse_delta"] = {key: after[key] - before[key] for key in after}
        record["execute_fuse_delta"] = {key: end[key] - after[key] for key in end}
        assert not end["decode_errors"]
    print("\n__ANTON_BUILD__" + json.dumps(record) + "\n", flush=True)


if __name__ == "__main__":
    main(json.loads(Path(sys.argv[1]).read_text()))
