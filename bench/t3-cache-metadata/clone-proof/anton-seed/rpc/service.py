"""Keep the experiment's Git monitor outside the T3 command's lifetime."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

root = Path(os.environ["STRATA_HOME"]).parent
address = str(root / "handoff.sock")
if sys.argv[1] == "serve":
    inline = bool(os.environ.get("ANTON_BENCH_INLINE"))
    if inline:
        from helper import post
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(address)
        os.chmod(address, 0o600)
        server.listen(2)
        while True:
            conn, _ = server.accept()
            with conn, conn.makefile("rwb") as wire:
                if inline:
                    request = wire.read(4097)
                    name = os.fsdecode(request) if 0 < len(request) <= 4096 else ""
                else:
                    name = json.loads(wire.readline(4096))
                if (
                    not isinstance(name, str)
                    or Path(name).name != name
                    or name in ("", ".", "..")
                ):
                    wire.write(b"1\n")
                elif inline:
                    post(root / "profile/worktrees/fixture" / name)
                    wire.write(b"0\n")
                else:
                    wt = root / "profile/worktrees/fixture" / name
                    proc = subprocess.run(
                        [
                            sys.executable,
                            Path(__file__).with_name("helper.py"),
                            "post",
                            wt,
                        ],
                        timeout=30,
                        check=False,
                    )
                    wire.write(str(proc.returncode).encode() + b"\n")
                wire.flush()
else:
    if not (root / "receipt.json").exists():
        sys.exit(0)
    (wt,) = [
        Path(p)
        for p in sys.argv[2:]
        if Path(p).is_absolute()
        and Path(p).parent == root / "profile/worktrees/fixture"
    ]
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(35)
        client.connect(address)
        with client.makefile("rwb") as wire:
            wire.write(json.dumps(wt.name).encode() + b"\n")
            wire.flush()
            sys.exit(int(wire.readline(64)))
