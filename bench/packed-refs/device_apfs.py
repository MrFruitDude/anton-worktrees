"""Compare released binaries across a remount of a dedicated APFS image."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import itertools
import json
from pathlib import Path
import platform
import plistlib
import re
import tempfile

from bench import execute, fixture
from device_io import apfs, delta, flush, mac_stats, run
from footprint_mac import detach, image_capacity


@contextmanager
def remount(image, mount):
    mount.mkdir(exist_ok=True)
    attached = plistlib.loads(
        run(
            "hdiutil",
            "attach",
            "-plist",
            "-nobrowse",
            "-owners",
            "on",
            "-mountpoint",
            mount,
            image,
        )
    )
    try:
        name = next(
            Path(e["dev-entry"]).name
            for e in attached["system-entities"]
            if re.fullmatch(r"/dev/disk[0-9]+", e["dev-entry"])
        )

        def sample():
            raw = run("ioreg", "-l", "-r", "-c", "IOBlockStorageDriver", "-a")
            return mac_stats(plistlib.loads(raw), name)

        yield sample
    finally:
        detach(mount)


def trial(base, binary):
    with apfs(base, owners=True) as (root, _, sample):
        git, repo, env, expected = fixture(root, 100_000)
        state = dict(
            env, STRATA_HOME=str(root / "state"), STRATA_TRACE=str(base / "hits")
        )
        control = root / "positive.bin"
        control.write_bytes(hashlib.shake_256(b"control").digest(1024 * 1024))
        flush(root, False)
        before = sample()
        source_capacity = image_capacity(root)
        if binary is not None:
            execute([binary, "register", repo], state)
            warmed = execute([binary, "warm"], state)[0]
            assert any(json.loads(line).get("warm") for line in warmed.splitlines())
        flush(root, False)
        setup = delta(before, sample())

    phases = {}
    with remount(base / "private.sparseimage", root) as sample:
        start_capacity = image_capacity(root)
        for index, encounter in enumerate(("remounted", "repeat")):
            dst = root / f"wt-{index}"
            dispatch = [git] if binary is None else [binary, "dispatch", git]
            before = sample()
            _, create = execute(
                [*dispatch, "-C", repo, "worktree", "add", "--detach", dst, "HEAD"],
                state,
            )
            flush(root, False)
            middle = sample()
            status, first = execute([git, "-C", dst, "status", "--porcelain"], env)
            assert status == b""
            flush(root, False)
            after = sample()
            phases[encounter] = {
                "create_device": delta(before, middle),
                "status_device": delta(middle, after),
                "create_process": create,
                "status_process": first,
            }
        final_capacity = image_capacity(root)
        for index in range(2):
            dest = root / f"wt-{index}"
            assert all(
                hashlib.sha256((dest / name).read_bytes()).digest() == digest
                for name, digest in expected.items()
            )
        name = next(iter(expected))
        old = (repo / name).read_bytes()
        changed = root / "wt-0" / name
        changed.write_bytes(bytes([old[0] ^ 1]) + old[1:])
        assert execute(
            [git, "-C", changed.parent.parent, "status", "--porcelain"], env
        )[0].startswith(b" M ")
        assert (repo / name).read_bytes() == (root / "wt-1" / name).read_bytes() == old
        trace = base / "hits"
        hits = trace.read_text().splitlines() if trace.exists() else []
        assert hits == ([] if binary is None else ["seed-hit", "seed-hit"])
        before = sample()
        with control.open("rb") as handle:
            fcntl.fcntl(handle, 48, 1)  # F_NOCACHE on Darwin
            assert len(handle.read()) == 1024 * 1024
        read_control = delta(before, sample())
        assert read_control["read_bytes"] >= 1024 * 1024
    return dict(
        phases=phases,
        setup_device=setup,
        source_capacity=source_capacity,
        prepared_capacity=start_capacity,
        final_capacity=final_capacity,
        positive_read_control=read_control,
        verified_checkouts=2,
        seed_hits=len(hits),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "candidate", "scratch", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    binaries = {
        "stock": None,
        "alpha3": args.baseline.resolve(),
        "alpha4": args.candidate.resolve(),
    }
    data = dict(
        status="RUNNING",
        platform=platform.platform(),
        git=run("git", "--version").decode().strip(),
        binary_sha256={
            k: hashlib.sha256(v.read_bytes()).hexdigest()
            for k, v in binaries.items()
            if v
        },
        trials=[],
    )
    for block, order in enumerate(itertools.permutations(binaries), 1):
        for arm in order:
            with tempfile.TemporaryDirectory(dir=args.scratch) as folder:
                row = trial(Path(folder).resolve(), binaries[arm])
            data["trials"].append(dict(block=block, arm=arm, **row))
            args.output.write_text(json.dumps(data, indent=2) + "\n")
            print(block, arm, flush=True)
    data["status"] = "COMPLETE"
    args.output.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
