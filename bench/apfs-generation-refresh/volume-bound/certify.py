"""Certify raw Git blobs on a sealed, private alpha.4 seed before serving the trial."""

import fcntl
import hashlib
import os
from pathlib import Path
import stat
import struct
import tempfile

from stream_attr import stream_facts
from volume_attr import volume
from trial import data_oid


def certify(seed, rows):
    bundle = seed.parent
    with (bundle.parent / "lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        uuid = volume(lock.fileno())
        seed_dev = os.fstat(lock.fileno()).st_dev
        records = bytearray(b"ANTSTR02" + uuid)
        count = payload = 0
        for name, (mode, oid, size) in rows.items():
            if mode not in (b"100644", b"100755") or size == 0:
                continue
            with (seed / os.fsdecode(name)).open("rb") as source:
                info = os.fstat(source.fileno())
                assert stat.S_ISREG(info.st_mode) and info.st_flags & stat.UF_IMMUTABLE
                facts = stream_facts(source.fileno())
                if facts is None:
                    continue
                data = source.read()
                if data_oid(data) != oid:
                    continue
                assert stream_facts(source.fileno()) == facts and len(data) == size
                dev, _, stream = facts
                if dev != seed_dev:
                    continue
                records += (
                    struct.pack(
                        "<IQQ20sB", len(name), stream, size, oid, int(b"\r" not in data)
                    )
                    + name
                )
                count += 1
                payload += size
        records.extend(hashlib.sha256(records).digest())
        with tempfile.NamedTemporaryFile(dir=bundle, delete=False) as temp:
            temp.write(records)
        os.chmod(temp.name, 0o400)
        cert = bundle / "generation-proof.bin"
        Path(temp.name).replace(cert)
        return cert, dict(files=count, bytes=payload, certificate_bytes=len(records))
