"""Materialize the pinned public fixture inside an isolated T3 cache build."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import resource
import shutil
import stat
import subprocess
import sys
import time

FIXTURE_TREES = {
    "19b4ff3ab50aaffa2621f0bb6348d67c0c9ee877": 256,
    "dc2bc7102cf41b0ebacbc8b0534d7baac7060d09": 1615,
}


def stream_fixture(git, prefix, files, tree, mode):
    # This tree has no attributes, submodules, export substitutions or filters.
    # An arbitrary repository can require different checkout and archive bytes.
    archive = [git, *prefix, "-c", "tar.umask=0022", "archive", "--format=tar", tree]
    if mode == "direct":
        extract = ["/usr/bin/tar", "--hfsCompression", "-xpf", "-", "--no-same-owner", "-C", files]
        with subprocess.Popen(archive, stdout=subprocess.PIPE) as source:
            try:
                result = subprocess.run(extract, stdin=source.stdout)
            finally:
                source.stdout.close()
            if any((result.returncode, source.wait())):
                raise RuntimeError("private fixture extraction failed")
        return
    convert = ["/usr/bin/tar", "-cf", "-", "--format", "cpio", "@-"]
    extract = ["/usr/bin/ditto", "-x", "--noclone", "--hfsCompression", "-", files]
    with ExitStack() as processes:
        source = processes.enter_context(subprocess.Popen(archive, stdout=subprocess.PIPE))
        converter = processes.enter_context(subprocess.Popen(convert, stdin=source.stdout, stdout=subprocess.PIPE))
        source.stdout.close()
        try:
            result = subprocess.run(extract, stdin=converter.stdout)
        finally:
            converter.stdout.close()
        if any((result.returncode, converter.wait(), source.wait())):
            raise RuntimeError("private fixture extraction failed")


def main():
    cache, log, mode, git, link_mode, *args = sys.argv[1:]
    index = Path(os.environ["GIT_INDEX_FILE"])
    files = index.parent / "files"
    assert index.parent.name.startswith(".staging-") and index.parent.parent.parent == Path(cache)
    assert f"--work-tree={files}" in args
    split = args.index("read-tree")
    tree = args[-1]
    assert tree in FIXTURE_TREES and args[split:] == ["read-tree", "--reset", "-u", tree]
    def cpu():
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
        return time.process_time() + children.ru_utime + children.ru_stime
    cpu_start = cpu()
    stage_start = time.monotonic()
    start = time.monotonic()
    if mode in ("streamed", "direct"):
        assert not any(files.iterdir())
        subprocess.run([git, *args[:split], "read-tree", "--reset", tree], check=True)
        stream_fixture(git, args[:split], files, tree, mode)
        # Archive extraction may set 0777; use the mode created by native Git
        # under this fixture's checkout umask. lchmod leaves the target intact.
        os.lchmod(files / "link", int(link_mode, 8))
    else:
        subprocess.run([git, *args], check=True)
        start = time.monotonic()
        if mode == "compressed":
            prepared = index.parent / "new"
            previous = index.parent / "old"
            subprocess.run(["/usr/bin/ditto", "--noclone", "--hfsCompression", files, prepared], check=True)
            files.rename(previous)
            prepared.rename(files)
            shutil.rmtree(previous)
    wall = time.monotonic() - start
    entries = sorted(files.rglob("*.ts"))
    assert len(entries) == FIXTURE_TREES[tree]
    assert stat.S_IMODE(entries[0].stat().st_mode) == 0o755
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o644 for p in entries[1:])
    assert (files / "link").readlink() == entries[0].relative_to(files)
    assert stat.S_IMODE((files / "link").lstat().st_mode) == int(link_mode, 8)
    count = sum(bool(p.stat().st_flags & 32) for p in entries)
    assert (count == 0) if mode == "builtin" else (0 < count <= len(entries))
    with open(log, "x") as output:
        json.dump(dict(wall_s=wall, compressed=count, file_count=len(entries), symlink_mode=link_mode,
                       stage_wall_s=time.monotonic()-stage_start, stage_cpu_s=cpu()-cpu_start), output)


if __name__ == "__main__":
    main()
