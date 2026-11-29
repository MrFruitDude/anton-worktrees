"""Verify virtual-disk read accounting with an isolated uncached 4 MiB read."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile

import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]

from zerocopy_apfs import Image, delta

F_NOCACHE = 48
SIZE = 4 << 20


def control(image):
    payload = hashlib.shake_256(b"anton APFS read counter control").digest(SIZE)
    file = image.mount / "control.bin"
    with file.open("wb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    image.detach()
    image.attach()
    disk = image.disk()
    before = image.counters(disk)
    with file.open("rb", buffering=0) as f:
        fcntl.fcntl(f, F_NOCACHE, 1)
        actual = f.read()
    after = image.counters(disk)
    assert actual == payload
    counters = delta(before, after)
    assert counters and counters["Bytes (Read)"] >= SIZE and counters["Operations (Read)"] > 0
    return dict(method="remount and F_NOCACHE", bytes_read=SIZE, sha256=hashlib.sha256(actual).hexdigest(),
                image_disk=disk, counter_before=before, counter_after=after, counters=counters)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as directory:
        image = Image(Path(directory))
        try:
            image.attach()
            result = control(image)
            args.output.write_text(json.dumps(result,indent=2)+"\n")
            print(result["counters"])
        finally:
            image.detach()
