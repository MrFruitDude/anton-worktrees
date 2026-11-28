"""Private APFS page-sharing experiment using deterministic JSON lock data and an RGB image."""

import argparse
import fcntl
import hashlib
import json
import os
import platform
import plistlib
import struct
import tempfile
from pathlib import Path
from bench import LIB, MIB, GIT, arm, fixture, require, run

NAMES = ("package-lock.json", "texture.ppm")


def change(repo, i):
    lock, texture = [repo / n for n in NAMES]
    if not i:
        packages = {
            f"node_modules/module-{n:05}": {
                "version": "1.0.0",
                "resolved": f"https://registry.example.invalid/module-{n:05}/-/module-{n:05}-1.0.0.tgz",
                "integrity": "sha256-" + hashlib.sha256(str(n).encode()).hexdigest(),
            }
            for n in range(16384)
        }
        lock.write_text(
            json.dumps(
                dict(name="atlas", lockfileVersion=3, packages=packages), indent=2
            )
            + "\n"
        )
        texture.write_bytes(
            b"P6\n2048 1024\n255\n"
            + hashlib.shake_256(b"RGBA fixture texture RGB").digest(2048 * 1024 * 3)
        )
    else:
        data = lock.read_bytes()
        for n in (200 * i, 7000 + 710 * i):
            idx = data.index(
                b'"version": "1.0.0"',
                data.index(f'"node_modules/module-{n:05}"'.encode()),
            )
            idx += len(b'"version": "1.0.')
            with lock.open("r+b") as f:
                f.seek(idx)
                f.write(str(i).encode())
        require(len(json.loads(lock.read_text())["packages"]) == 16384, "invalid lock")
        with texture.open("r+b") as f:
            for offset in [
                1024 * 1024 + i * 4096 + 4090,
                3 * 1024 * 1024 + i * 4096 + 144,
            ]:
                f.seek(offset)
                f.write(bytes([i]) * 18)


def device(root):
    info = plistlib.loads(run("diskutil", "info", "-plist", root))
    ref = info["APFSContainerReference"]
    [container] = plistlib.loads(run("diskutil", "apfs", "list", "-plist", ref))[
        "Containers"
    ]
    [store] = container["PhysicalStores"]
    return plistlib.loads(run("diskutil", "info", "-plist", store["DeviceIdentifier"]))[
        "ParentWholeDisk"
    ]


def nodes(node):
    yield node
    for child in node.get("IORegistryEntryChildren", []):
        yield from nodes(child)


def mapping(p):
    result = []
    with p.open("rb") as f:
        for off in range(0, p.stat().st_size, 4096):
            size = min(4096, p.stat().st_size - off)
            reply = fcntl.fcntl(f, 65, struct.pack("=Iqq", 0, size, off))
            _, span, addr = struct.unpack("=Iqq", reply)
            require(
                span >= size and addr >= 0,
                f"invalid physical map for {p}: {span}, {addr}",
            )
            result.append(addr)
    return result


def unique_payload(roots):
    return {
        name: len({off for tree in roots for off in mapping(tree / name)}) * 4096
        for name in NAMES
    }


class Probe:
    unique_payload = staticmethod(unique_payload)

    def counters(self, root):
        require(LIB.sync_volume_np(os.fsencode(root), 1) == 0, "volume flush")
        bsd = device(root)
        registry = plistlib.loads(
            run("ioreg", "-l", "-r", "-c", "IOBlockStorageDriver", "-a")
        )
        matches = []
        for parent in registry:
            for node in nodes(parent):
                stats = node.get("Statistics", {})
                if "Bytes (Write)" in stats and any(
                    n.get("BSD Name") == bsd and n.get("Whole") for n in nodes(node)
                ):
                    matches.append(stats)
        require(len(matches) == 1, f"ambiguous block counters for {bsd}")
        return {
            k: matches[0][k]
            for k in [
                "Bytes (Write)",
                "Operations (Write)",
                "Bytes (Read)",
                "Operations (Read)",
            ]
        }

    def delta(self, start, end):
        d = {k: end[k] - start[k] for k in start}
        require(min(d.values()) >= 0, "device counters reset")
        return d

    def control(self, root):
        p = root / "control.bin"
        a = self.counters(root)
        with p.open("wb") as f:
            fcntl.fcntl(f, 48, 1)
            f.write(hashlib.shake_256(b"control").digest(MIB))
            f.flush()
            os.fsync(f.fileno())
        self.control_data = self.delta(a, self.counters(root))
        require(self.control_data["Bytes (Write)"] >= MIB, "uncalibrated block writer")
        p.unlink()

    def sharing(self, trees, control_dir=None):
        try:
            # Known negative and positive controls prevent false equality on virtual mappings.
            parent = control_dir or trees[0].parents[4]
            a, b, c = (parent / n for n in ["map-a", "map-b", "map-c"])
            try:
                a.write_bytes(os.urandom(MIB))
                b.write_bytes(a.read_bytes())
                require(
                    LIB.clonefile(os.fsencode(a), os.fsencode(c), 3) == 0,
                    "clone control",
                )
                require(
                    LIB.sync_volume_np(os.fsencode(parent), 1) == 0,
                    "flush initial controls",
                )
                require(
                    mapping(a) == mapping(c) and set(mapping(a)).isdisjoint(mapping(b)),
                    "physical controls failed",
                )
                with c.open("r+b") as f:
                    f.seek(128 * 4096)
                    f.write(b"Z" * 4096)
                    f.flush()
                    os.fsync(f.fileno())
                require(
                    LIB.sync_volume_np(os.fsencode(parent), 1) == 0,
                    "flush changed controls",
                )
                control_equal = [x == y for x, y in zip(mapping(a), mapping(c))]
                require(
                    not control_equal[128] and sum(control_equal) > 128,
                    f"partial CoW calibration: {sum(control_equal)}/256 shared, write shared={control_equal[128]}",
                )
                records = []
                for prev, cur in zip(trees, trees[1:]):
                    for name in NAMES:
                        src, dst = prev / name, cur / name
                        x, y = mapping(src), mapping(dst)
                        old, new = src.read_bytes(), dst.read_bytes()
                        same = [
                            old[i : i + 4096] == new[i : i + 4096]
                            for i in range(0, len(old), 4096)
                        ]
                        matched = [a == b for a, b in zip(x, y)]
                        require(len(x) == len(y) == len(same), "unexpected size")
                        require(
                            not any(m and not s for m, s in zip(matched, same)),
                            "different bytes share a physical offset",
                        )
                        records.append(
                            dict(
                                name=name,
                                total=len(x),
                                same_bytes=sum(same),
                                same_physical=sum(matched),
                            )
                        )
                return dict(
                    method="F_LOG2PHYS_EXT, private disk image",
                    control_shared_after_one_page_write=sum(control_equal),
                    control_pages=len(control_equal),
                    transitions=records,
                )
            finally:
                for f in [a, b, c]:
                    f.unlink(missing_ok=True)
        except OSError as exc:
            return dict(method="F_LOG2PHYS_EXT", unavailable=repr(exc))


def clean_env(home):
    return dict(
        PATH="/usr/bin:/bin:/usr/sbin:/sbin",
        HOME=str(home),
        LC_ALL="C",
        LANG="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_AUTHOR_NAME="Bench",
        GIT_COMMITTER_NAME="Bench",
        GIT_AUTHOR_EMAIL="bench@example.invalid",
        GIT_COMMITTER_EMAIL="bench@example.invalid",
        GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("bin", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--pairs", type=int, default=2)
    p.add_argument(
        "--mixed",
        action="store_true",
        help="Also exercise directory, link, rename, removal and mode transitions",
    )
    p.add_argument(
        "--exact",
        action="store_true",
        help="Measure the shipping exact warmer on the same revisions",
    )
    a = p.parse_args()
    require(not a.output.exists(), "output exists")
    binary = a.bin.resolve()
    os.umask(0o022)
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="pages-") as td:
        base = Path(td).resolve()
        home = base / "home"
        home.mkdir()
        env = clean_env(home)
        origin = base / "origin"
        revs = fixture(origin, env, change, mixed=a.mixed)
        out = dict(
            revisions=revs,
            files={n: (origin / n).stat().st_size for n in NAMES},
            os=platform.platform(),
            git=run(GIT, "--version").decode().strip(),
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            arms=[],
        )
        for i in range(a.pairs):
            modes = (
                ["exact"]
                if a.exact
                else [["adjacent", "pages"], ["pages", "adjacent"]][i % 2]
            )
            for mode in modes:
                print(f"Pair {i + 1}, {mode}", flush=True)
                with tempfile.TemporaryDirectory(dir=base) as scratch:
                    row = arm(
                        Path(scratch) / "arm",
                        origin,
                        revs,
                        mode,
                        binary,
                        env,
                        False,
                        io_probe=Probe(),
                    )
                    out["arms"].append(dict(pair=i + 1, **row))
                    a.output.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
