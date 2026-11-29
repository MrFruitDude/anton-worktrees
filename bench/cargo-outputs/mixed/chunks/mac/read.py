"""Check the final archive CLI against native file slices."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

binary = Path(sys.argv[1]).resolve(strict=True)
stock = Path("tree-a/generated/original.bin").read_bytes()
rows = []
for mode in ("whole", "fixed", "gear"):
    for offset, size in ((0, 0), (0, 8192), (4089, 123), (7361, 35203), (len(stock) - 23, 23)):
        data = subprocess.check_output([binary, "read", f"{mode}.archive", "tree-00/generated/original.bin",
                                        str(offset), str(size)], timeout=10)
        assert data == stock[offset:offset + size]
        rows.append({"mode": mode, "offset": offset, "size": size,
                     "sha256": hashlib.sha256(data).hexdigest(), "byte_match": True})
    assert subprocess.check_output([binary, "read", f"{mode}.archive",
                                    "tree-01/generated/empty.bin", "0", "0"]) == b""
bad = subprocess.run([binary, "read", "fixed.archive", "tree-00/generated/original.bin",
                      str(len(stock)), "1"], capture_output=True, timeout=10)
missing = subprocess.run([binary, "read", "fixed.archive", "absent", "0", "1"],
                         capture_output=True, timeout=10)
assert bad.returncode and missing.returncode and not bad.stdout and not missing.stdout
print(json.dumps({"state": "complete", "ranges": rows, "invalid_range_rejected": True,
                  "unknown_entry_rejected": True, "empty_item_read": True}, indent=2))
