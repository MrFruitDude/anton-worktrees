"""Compare native base-metadata capture with the original independent format writer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

CHUNKS = Path(__file__).resolve().parents[4] / 'bench/cargo-outputs/mixed/chunks'
sys.path.insert(0, str(CHUNKS / 'metadata'))
import capture


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def qualify(binary, archive, inventory_file, scratch):
    inventory = json.loads(inventory_file.read_bytes())
    roots = [group['root'] for group in inventory['groups']]
    rows = []
    checks = []
    reference = None
    for n, order in enumerate((('rust', 'python'), ('python', 'rust'))):
        for kind in order:
            dest = scratch / f'{kind}-{n}.side'
            start = time.perf_counter()
            if kind == 'rust':
                output = subprocess.check_output(
                    [binary, 'capture-base-metadata', archive, dest, *roots])
                counts = json.loads(output)
                counts = dict(directories=counts['directories'], files=counts['files'])
                assert dest.stat().st_mode & 0o777 == 0o600
            else:
                dirs, files, coverage = capture.capture(inventory, verify_content=True)
                assert not coverage['rejected_file_paths']
                capture.emit(dest, capture.bind_archive(archive, inventory), dirs, files)
                counts = dict(directories=len(dirs), files=len(files))
            elapsed = time.perf_counter() - start
            hash_value = digest(dest)
            if reference is None:
                reference = dest.read_bytes()
            assert dest.read_bytes() == reference
            checks.append(dict(method=kind, block=n, seconds=elapsed, bytes=dest.stat().st_size,
                               sha256=hash_value, **counts))
        rows.append(list(order))
    # Existing output must survive either a successful capture or a later failure.
    keep = scratch / 'keep'
    keep.write_bytes(b'keep')
    result = subprocess.run([binary, 'capture-base-metadata', archive, keep, *roots], capture_output=True)
    assert result.returncode != 0 and keep.read_bytes() == b'keep'
    return dict(archive_sha256=digest(archive), inventory_sha256=digest(inventory_file),
                rounds=rows, samples=checks, protected_existing_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('binary', 'archive', 'inventory', 'scratch', 'output'):
        parser.add_argument('--'+flag, type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch) as root:
        result = qualify(args.binary.resolve(), args.archive.resolve(), args.inventory.resolve(), Path(root))
    result.update(kernel=os.uname().release, binary_sha256=digest(args.binary), runner_sha256=digest(Path(__file__)))
    with args.output.open('x') as destination:
        json.dump(result, destination, indent=2)
        destination.write('\n')


if __name__ == '__main__':
    main()
