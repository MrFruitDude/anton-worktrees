"""Prove the aggregate archive recipe-reference guard independently."""
import json
from pathlib import Path
import struct
import subprocess
import sys

binary = Path(sys.argv[1]).resolve()
archive = Path("oversized-refs.archive")
count = (1 << 20) + 1
index = {"chunks": [{"offset": 0, "stored": 1, "raw": 1}],
         "recipes": [[0] * count],
         "items": [{"path": "tree-00/data", "recipe": 0, "bytes": count, "sha256": "0" * 64}]}
archive.write_bytes(b"x" + json.dumps(index, separators=(",", ":")).encode() +
                    struct.pack("<QQ8s", 1, 0, b"ANTLAB03"))
row = subprocess.run([binary, "read", archive, "tree-00/data", "0", "1"],
                     capture_output=True, timeout=15)
assert row.returncode != 0 and not row.stdout and b"recipe references exceed limit" in row.stderr
print(json.dumps({"limit": count - 1, "tested": count, "exit": row.returncode,
                  "stderr": row.stderr.decode().strip(), "status": "pass"}, indent=2))
