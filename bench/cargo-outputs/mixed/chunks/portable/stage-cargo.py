"""Stream locally available locked registry packages for an offline native build."""
from pathlib import Path
import hashlib
import sys
import tarfile
import tomllib


def index_entry(name):
    if len(name) < 3:
        return Path(str(len(name))) / name
    if len(name) == 3:
        return Path("3") / name[0] / name
    return Path(name[:2]) / name[2:4] / name


registry = Path(sys.argv[1]).resolve(strict=True) / "registry"
cache, = (registry / "cache").glob("index.crates.io-*")
idx = registry / "index" / cache.name
lock = tomllib.loads(Path("Cargo.lock").read_text())
paths = {idx / "config.json"}
for package in lock["package"]:
    if not package.get("source", "").startswith("registry+"):
        continue
    name = package["name"]
    entry = idx / ".cache" / index_entry(name)
    if entry.exists():
        paths.add(entry)
    archive = cache / f'{name}-{package["version"]}.crate'
    if archive.exists():
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == package["checksum"]
        paths.add(archive)
with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
    for path in sorted(paths):
        tar.add(path, arcname=str(Path("private-cargo-home/registry") / path.relative_to(registry)))
