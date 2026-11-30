"""Probe whether Btrfs can deduplicate an exact non-page-aligned EOF tail."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import capacity as cap
from inventory import ARCHIVE_SHA, digest


def tail_dedupe(target, scratch):
    length = target.stat().st_size % cap.PAGE
    offset = target.stat().st_size - length
    assert length
    before = target.stat()
    expected = digest(target)
    result = dict(offset=offset, requested_bytes=length)
    with tempfile.NamedTemporaryFile(mode="w+b", dir=scratch) as donor, target.open("r+b") as dest:
        dest.seek(offset)
        donor.seek(cap.PAGE)
        donor.write(dest.read(length))
        donor.flush()
        os.fsync(donor.fileno())
        cap.flush(scratch)
        data = cap.DEDUP_HEADER.pack(cap.PAGE, length, 1, 0, 0)
        data += cap.DEDUP_RESULT.pack(dest.fileno(), offset, 0, 0, 0)
        data = bytearray(data)
        try:
            fcntl.ioctl(donor, cap.FIDEDUPERANGE, data, True)
        except OSError as error:
            result.update(ioctl_errno=error.errno, status=None, accepted_bytes=0)
        else:
            _, _, accepted, status, _ = cap.DEDUP_RESULT.unpack_from(data, cap.DEDUP_HEADER.size)
            result.update(ioctl_errno=None, status=status, accepted_bytes=accepted)
            if status == 0 and accepted == length:
                mapping = cap.mapped_pieces(cap.maps(Path(donor.name)), cap.PAGE, length)
                assert mapping == cap.mapped_pieces(cap.maps(target), offset, length)
                result["mapped_eof_shared"] = True
    after = target.stat()
    assert digest(target) == expected
    for field in ("st_ino", "st_mode", "st_size", "st_mtime_ns"):
        assert getattr(after, field) == getattr(before, field)
    result["inode_mode_size_mtime_and_bytes_verified"] = True
    return result


def replace_unpublished(target, pack, spans):
    """Build a new file with a small private tail and aligned pack-backed body."""
    before = target.stat()
    expected = digest(target)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output, pack.open("rb") as origin:
        stage = Path(output.name)
        try:
            with target.open("rb") as source:
                tail = before.st_size % cap.PAGE
                source.seek(before.st_size-tail)
                output.seek(before.st_size-tail)
                output.write(source.read())
            output.flush()
            for offset, position, length in spans:
                fcntl.ioctl(output, 0x4020940D, cap.struct.pack("=qQQQ", origin.fileno(), offset, length, position))
            os.fchmod(output.fileno(), stat.S_IMODE(before.st_mode))
            os.fsync(output.fileno())
            os.utime(stage, ns=(before.st_atime_ns, before.st_mtime_ns))
            assert digest(stage) == expected
            stage.replace(target)
        finally:
            stage.unlink(missing_ok=True)
    after = target.stat()
    assert digest(target) == expected and after.st_ino != before.st_ino
    assert after.st_mode == before.st_mode and after.st_mtime_ns == before.st_mtime_ns


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "scratch", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    assert digest(args.archive) == ARCHIVE_SHA
    asset = "apps/web/src/terminal/ghostty/fonts/SymbolsNerdFontMono-Regular.woff2"
    with tempfile.TemporaryDirectory(prefix="font-tail-probe-", dir=args.scratch) as directory:
        root = Path(directory)
        subprocess.run(["chattr", "+m", root], check=True)
        font = root / "font.woff2"
        with tarfile.open(args.archive) as archive:
            member = next(m for m in archive if m.name.lstrip("./") == asset)
            with archive.extractfile(member) as payload:
                font.write_bytes(payload.read())
        assert font.stat().st_size == 1177576
        data = tail_dedupe(font, root)
        data.update(asset_bytes=font.stat().st_size, asset_sha256=digest(font))
    with args.output.open("x") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
