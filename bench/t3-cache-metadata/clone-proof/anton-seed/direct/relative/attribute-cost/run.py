"""Compare three Darwin attribute writes on cloned trees on a disposable APFS image."""

import argparse
import ctypes as ct
import hashlib
import itertools
import json
import os
import platform
import plistlib
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from materialize import GIT, HEAD, TREE, manifest

LIB = ct.CDLL(None, use_errno=True)
IMMUTABLE = 2


def call(*cmd):
    return subprocess.check_output(cmd, stderr=subprocess.PIPE, timeout=180)


def clone(source, dest):
    if LIB.clonefile(os.fsencode(source), os.fsencode(dest), 3):
        errno = ct.get_errno()
        raise OSError(errno, os.strerror(errno), str(dest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("fixture", "tool", "output"):
        parser.add_argument("--" + arg, required=True, type=lambda v: Path(v).resolve())
    args = parser.parse_args()
    assert call(
        GIT, "-C", args.fixture, "rev-parse", "HEAD", "HEAD^{tree}"
    ).decode().splitlines() == [HEAD, TREE]
    names = call(GIT, "-C", args.fixture, "ls-files", "-z").rstrip(b"\0").split(b"\0")
    assert len(names) == 6001
    with tempfile.TemporaryDirectory(prefix="ant-fdcost-", dir="/private/tmp") as tmp:
        base = Path(tmp)
        archive, mount, image = (
            base / "source.tar",
            base / "volume",
            base / "fresh.sparseimage",
        )
        mount.mkdir()
        call(
            GIT,
            "-C",
            args.fixture,
            "archive",
            "--format=tar",
            "--output",
            archive,
            "HEAD",
        )
        call(
            "/usr/bin/hdiutil",
            "create",
            "-quiet",
            "-size",
            "3g",
            "-fs",
            "APFS",
            "-type",
            "SPARSE",
            image,
        )
        call(
            "/usr/bin/hdiutil",
            "attach",
            "-quiet",
            "-nobrowse",
            "-owners",
            "on",
            "-mountpoint",
            mount,
            image,
        )
        try:
            assert (
                plistlib.loads(call("/usr/sbin/diskutil", "info", "-plist", mount))[
                    "FilesystemType"
                ]
                == "apfs"
            )
            plain, sealed = mount / "plain", mount / "sealed"
            plain.mkdir()
            call("/usr/bin/tar", "xf", archive, "-C", plain)
            expected = manifest(plain, names)
            clone(plain, sealed)
            call("/usr/bin/chflags", "-R", "uchg", sealed)
            components = [os.fsdecode(rel) for rel in names]
            parents = {
                p.parent
                for name in components
                for p in (Path(name), *Path(name).parents)
            }
            nodes = [Path(n) for n in components] + sorted(parents)
            rows = []
            for block, order in enumerate(
                itertools.permutations(("all", "times", "flags"))
            ):
                for arm in order:
                    root = mount / "worktree"
                    clone(plain if arm == "times" else sealed, root)
                    # A directory clone can change its root timestamp. Record
                    # every destination's actual input before updating flags.
                    old = {}
                    for p in nodes:
                        initial = (root / p).lstat()
                        assert bool(initial.st_flags & IMMUTABLE) == (arm != "times"), p
                        old[p] = initial.st_mtime_ns
                    before = resource.getrusage(resource.RUSAGE_CHILDREN)
                    begin = time.time_ns()
                    elapsed = int(call(args.tool, arm, root).strip()) / 1e6
                    end = time.time_ns()
                    after = resource.getrusage(resource.RUSAGE_CHILDREN)
                    for p in nodes:
                        st = (root / p).lstat()
                        assert not st.st_flags & IMMUTABLE, p
                        if arm == "flags":
                            assert st.st_mtime_ns == old[p], p
                        else:
                            assert (
                                begin <= st.st_mtime_ns <= end
                                and begin / 1e9 <= st.st_birthtime <= end / 1e9
                            ), p
                    assert manifest(root, names) == expected
                    rows.append(
                        {
                            "arm": arm,
                            "block": block,
                            "phase_ms": elapsed,
                            "cpu_ms": (
                                (after.ru_utime - before.ru_utime)
                                + (after.ru_stime - before.ru_stime)
                            )
                            * 1000,
                            "verified": True,
                        }
                    )
                    shutil.rmtree(root)
            assert all((sealed / p).lstat().st_flags & IMMUTABLE for p in nodes)
        finally:
            # Closing the private volume also disposes of its sealed files.
            call("/usr/bin/hdiutil", "detach", mount)
    args.output.write_text(
        json.dumps(
            {
                "status": "COMPLETE",
                "macos": platform.mac_ver()[0],
                "head": HEAD,
                "tree": TREE,
                "files": len(names),
                "entries": len(nodes),
                "manifest": expected,
                "tool_sha256": hashlib.sha256(args.tool.read_bytes()).hexdigest(),
                "rows": rows,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
