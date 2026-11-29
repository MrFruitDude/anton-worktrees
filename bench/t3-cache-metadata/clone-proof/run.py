#!/usr/bin/env python3
"""Pair APFS clone proof with native Git-blob SHA on detached fixture trees."""
import argparse
import ctypes
import json
import mmap
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
LIBC.clonefile.restype = ctypes.c_int


def run(*args, env=None, expect=0):
    start = time.perf_counter_ns()
    proc = subprocess.run(args, capture_output=True, env=env, check=False)
    elapsed = round((time.perf_counter_ns() - start) / 1_000_000, 3)
    output = proc.stdout.decode()
    if proc.returncode != expect:
        raise RuntimeError(f"{args}: {proc.returncode}; {output}; {proc.stderr.decode()}")
    fields = {
        key: float(value) if "." in value else int(value)
        for key, value in re.findall(r"(\w+)=([\d.]+)", output)
    }
    return dict(exit_code=proc.returncode, wall_ms=elapsed, **fields, details=output.splitlines()[1:])


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])


def clone(source, target):
    start = time.perf_counter_ns()
    if LIBC.clonefile(os.fsencode(source), os.fsencode(target), 0):
        raise OSError(ctypes.get_errno(), "clonefile")
    return round((time.perf_counter_ns() - start) / 1_000_000, 3)


def modified(data):
    return bytes([data[0] ^ 1]) + data[1:]


def write_in_place(path):
    with path.open("r+b", buffering=0) as file:
        data = file.read(1)
        file.seek(0)
        file.write(modified(data))


def replace(path, changed):
    replacement = path.with_name("replacement-proof-file")
    data = path.read_bytes()
    replacement.write_bytes(modified(data) if changed else data)
    os.chmod(replacement, stat.S_IMODE(path.stat().st_mode))
    replacement.replace(path)


def run_fixture(fixture, work):
    proof = work / "proof"
    sha = work / "sha"
    for binary in (proof, sha):
        run("rustc", "--edition=2021", "-O", "-D", "warnings", HERE / f"{binary.name}.rs", "-o", binary)
    tree = work / "tree"
    tree.write_bytes(git(fixture, "ls-tree", "-r", "-z", "HEAD"))
    rows = tree.read_bytes().rstrip(b"\x00").split(b"\x00")
    assert len(rows) == 6001
    names = [row.split(b"\t", 1)[1] for row in rows]
    paths = work / "paths"
    paths.write_bytes(b"\x00".join(names) + b"\x00")
    donor = work / "native-donor"
    donor.mkdir()
    archive = work / "seed.tar"
    archive_ms = run("git", "-C", fixture, "archive", "-o", archive, "HEAD")["wall_ms"]
    extract_ms = run("tar", "-xf", archive, "-C", donor)["wall_ms"]
    archive.unlink()
    seed = work / "sealed-witness"
    witness_clone_ms = clone(donor, seed)
    seal_ms = run("chflags", "-R", "uchg", seed)["wall_ms"]
    try:
        certified = run(sha, seed, tree)
        assert certified["checked"] == len(rows) and certified["rejected"] == 0
        paired = []
        twin = []
        for i in range(4):
            for arm in (("direct", "twin") if i % 2 == 0 else ("twin", "direct")):
                start = time.perf_counter_ns()
                dst = work / f"{arm}-{i + 1}"
                result = {"trial": i + 1, "clone_ms": clone(seed if arm == "direct" else donor, dst)}
                if arm == "twin":
                    result["proof"] = run(proof, seed, dst, paths)
                    result["clone_and_proof_ms"] = round((time.perf_counter_ns() - start) / 1_000_000, 3)
                    result["sha"] = run(sha, dst, tree)
                    twin.append(result)
                    if i == 3:
                        for root, dirs, files in os.walk(dst):
                            for name in dirs + files:
                                assert not (os.lstat(Path(root) / name).st_flags & stat.UF_IMMUTABLE)
                        assert not (dst.stat().st_flags & stat.UF_IMMUTABLE)
                else:
                    result["unseal_ms"] = run("chflags", "-R", "nouchg", dst)["wall_ms"]
                    order = ("proof", "sha") if i % 2 == 0 else ("sha", "proof")
                    result["order"] = order
                    for kind in order:
                        result[kind] = run(proof, seed, dst, paths) if kind == "proof" else run(sha, dst, tree)
                    result["clone_unseal_and_proof_ms"] = round(
                        result["clone_ms"] + result["unseal_ms"] + result["proof"]["wall_ms"], 3
                    )
                    paired.append(result)
                assert result["proof"]["eligible"] == len(rows) and result["proof"]["fallback"] == 0
                assert result["sha"]["checked"] == len(rows) and result["sha"]["rejected"] == 0

        controls = {}
        target = ".gitattributes"
        one_row = work / "one-row"
        one_row.write_bytes(next(row for row in rows if row.endswith(b"\t.gitattributes")) + b"\x00")
        for case in ("ordinary-write", "mmap", "replace", "replace-same-bytes", "unrelated-fresh-clone", "exec-chmod",
                     "same-size-restored-mtime", "symlink", "case-alias", "attribute-omission",
                     "source-unsealed"):
            dst = work / case
            clone(seed, dst)
            run("chflags", "-R", "nouchg", dst)
            path = dst / target
            before = path.stat()
            if case == "ordinary-write":
                write_in_place(path)
            elif case == "replace":
                replace(path, changed=True)
            elif case == "replace-same-bytes":
                replace(path, changed=False)
            elif case == "unrelated-fresh-clone":
                unrelated = work / "unrelated-donor"
                unrelated.write_bytes(modified(path.read_bytes()))
                unrelated.chmod(stat.S_IMODE(before.st_mode))
                path.unlink()
                clone(unrelated, path)
            elif case == "exec-chmod":
                path.chmod(before.st_mode ^ stat.S_IXUSR)
            elif case == "same-size-restored-mtime":
                write_in_place(path)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                after = path.stat()
                assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
            elif case == "symlink":
                path.unlink()
                path.symlink_to(seed / target)
            elif case == "case-alias":
                intermediary = path.with_name(".intermediary-proof")
                path.rename(intermediary)
                intermediary.rename(path.with_name(".GITATTRIBUTES"))
                assert path.exists(), "expected case-insensitive APFS"
            elif case == "source-unsealed":
                os.chflags(seed / target, 0)
            if case == "mmap":
                case_results = {}
                with path.open("r+b") as file, mmap.mmap(file.fileno(), 0) as mapping:
                    for phase in ("mapped-clean", "mapped-dirty", "flushed"):
                        if phase == "mapped-dirty":
                            mapping[0] ^= 1
                        if phase == "flushed":
                            mapping.flush()
                        case_results[phase] = {
                            "proof": run(proof, seed, dst, paths, expect=1),
                            "sha": run(sha, dst, one_row, expect=int(phase != "mapped-clean")),
                        }
                case_results["unmapped"] = {"proof": run(proof, seed, dst, paths, expect=1),
                                            "sha": run(sha, dst, one_row, expect=1)}
                assert all(x["proof"]["fallback"] == 1 for x in case_results.values())
                controls[case] = case_results
                continue
            env = dict(os.environ, APFS_PROOF_OMIT_CLONE_ID="1") if case == "attribute-omission" else None
            try:
                metadata = run(proof, seed, dst, paths, env=env, expect=1)
                fallback = len(rows) if case == "attribute-omission" else 1
                assert metadata["fallback"] == fallback and metadata["eligible"] == len(rows) - fallback
                byte_mismatch = case in {"ordinary-write", "replace", "unrelated-fresh-clone", "exec-chmod", "same-size-restored-mtime", "symlink"}
                controls[case] = {"proof": metadata, "sha": run(sha, dst, one_row, expect=int(byte_mismatch))}
            finally:
                if case == "source-unsealed":
                    os.chflags(seed / target, stat.UF_IMMUTABLE)

        write_in_place(donor / target)
        changed = work / "clone-of-altered-donor"
        clone(donor, changed)
        changed_result = run(proof, seed, changed, paths, expect=1)
        assert changed_result["eligible"] == len(rows) - 1 and changed_result["fallback"] == 1
        assert "clone ID changed" in changed_result["details"][0]
        controls["altered-native-donor"] = {
            "proof": changed_result,
            "sha_clone": run(sha, changed, one_row, expect=1),
            "sha_witness": run(sha, seed, tree),
        }

        if seed.stat().st_dev != Path("/").stat().st_dev:
            foreign_volume = run(proof, seed, "/", paths, expect=1)
            assert foreign_volume["fallback"] == len(rows)
            assert "source and destination volume differ" in foreign_volume["details"][0]
            controls["foreign-volume"] = {"proof": foreign_volume}

        return {
            "macos": subprocess.check_output(["sw_vers"], text=True).splitlines(),
            "kernel": os.uname().release,
            "machine": os.uname().machine,
            "model": subprocess.check_output(["sysctl", "-n", "hw.model"], text=True).strip(),
            "fixture_head": git(fixture, "rev-parse", "HEAD").decode().strip(),
            "files": len(names),
            "directories_including_root": len({b""} | {
                b"/".join(path.split(b"/")[:i])
                for path in names for i in range(1, len(path.split(b"/")))
            }),
            "warm": {
                "native_donor_archive_ms": archive_ms,
                "native_donor_extract_ms": extract_ms,
                "witness_clone_ms": witness_clone_ms,
                "witness_seal_ms": seal_ms,
                "witness_sha": certified,
            },
            "paired": paired,
            "twin": twin,
            "controls": controls,
        }
    finally:
        run("chflags", "-R", "nouchg", seed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="t3-clone-proof-", dir="/private/tmp") as work:
        results = run_fixture(args.fixture.resolve(), Path(work))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
