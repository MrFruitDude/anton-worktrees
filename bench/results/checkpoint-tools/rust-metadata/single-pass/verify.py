"""Qualify a single full-source-pass archive and base metadata publisher on Linux."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import statistics
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
ROOT = REPO / "bench" / "cargo-outputs" / "mixed" / "chunks"
NATIVE = runpy.run_path(str(ROOT / "capacity" / "compare.py"))
BUFFER = runpy.run_path(str(REPO / "bench" / "results" / "checkpoint-tools" / "rust-metadata" /
                            "buffering" / "verify.py"))
HEAD = "72f51110314127c23cc1b76b9b678b976b01a0a4"
ORDER = (("separate", "combined"), ("combined", "separate"))
MIB = 1 << 20
EPOCH = 1_745_400_001_222_333_111


def read_input(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME), "rb")


def digest(path):
    with read_input(path) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fixture(root, inventory, selected=True):
    root.mkdir()
    source = json.loads(inventory.read_text())
    groups = source["groups"][:2]
    trees = NATIVE["make_trees"](root, groups)
    cases = []
    for index, (group, tree) in enumerate(zip(groups, trees, strict=True)):
        files = {}
        for suffix, size in ((".rlib", 6 * MIB), (".rmeta", 4 * MIB)):
            _, name, spec = min(
                (abs(size - spec["bytes"]), name, spec)
                for name, spec in group["files"].items()
                if name.endswith(suffix) and "/deps/" in name
                and (selected or 256 << 10 <= spec["bytes"] <= 1 << 20)
            )
            files[name] = spec
            dest = tree / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with read_input(Path(group["root"]) / name) as source, dest.open("xb") as output:
                shutil.copyfileobj(source, output)
            dest.chmod(0o640 if index == 0 else 0o750)
            os.utime(dest, ns=(EPOCH, EPOCH + len(files)))
            assert digest(dest) == spec["sha256"]
        cases.append(dict(root=str(tree), files=files))
    manifest = root / "inventory.json"
    manifest.write_text(json.dumps(dict(groups=cases)))
    return manifest, cases


def attributes(path):
    row = path.stat()
    return (row.st_ino, row.st_dev, row.st_mode, row.st_uid, row.st_gid, row.st_size,
            row.st_atime_ns, row.st_mtime_ns, row.st_ctime_ns, row.st_nlink)


def source_state(cases):
    out = {}
    for group in cases:
        tree = Path(group["root"])
        assert subprocess.check_output(["git", "status", "--porcelain"], cwd=tree) == b""
        out[tree] = attributes(tree)
        for name, spec in group["files"].items():
            assert digest(tree / name) == spec["sha256"]
            for path in (tree / name, *(tree / dir for dir in Path(name).parents)):
                out[path] = attributes(path)
    return out


def run_timed(command, files):
    with tempfile.TemporaryFile(dir=files) as stdout, tempfile.TemporaryFile(dir=files) as stderr:
        start = time.perf_counter_ns()
        child = subprocess.Popen(command, stdout=stdout, stderr=stderr)
        pending = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        elapsed = (time.perf_counter_ns() - start) / 1e9
        try:
            assert pending.si_pid == child.pid
            values, unavailable = BUFFER["proc_io"](child.pid)
        finally:
            _, status, usage = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
        stderr.seek(0)
        assert child.returncode == 0, stderr.read().decode()
        stdout.seek(0)
        output = json.load(stdout)
    raw = dict(wall_s=elapsed, user_cpu_s=usage.ru_utime, system_cpu_s=usage.ru_stime,
               process_cpu_s=usage.ru_utime + usage.ru_stime, proc_io=values, proc_io_unavailable=unavailable,
               max_rss_kib=usage.ru_maxrss)
    return output, raw


def sample(args, root, method, manifest, worktrees):
    end = root / "pair"
    archive, sidecar = end / "base.anton", end / "base.meta"
    if method == "separate":
        end.mkdir(mode=0o700)
        packed, first = run_timed([args.baseline, "create-indexed", manifest, archive], root)
        metadata, second = run_timed([args.checkpoint, "capture-base-metadata", archive, sidecar,
                                      *(group["root"] for group in worktrees)], root)
        assert metadata["files"] == packed["files"]
        stages = dict(archive=first, metadata=second)
    else:
        packed, combined = run_timed([args.combined, "create-indexed-pair", manifest, end], root)
        stages = dict(archive_and_metadata=combined)
    assert stat.S_IMODE(end.stat().st_mode) == 0o700
    assert set(end.iterdir()) == {archive, sidecar}
    for output in (archive, sidecar):
        assert stat.S_IMODE(output.stat().st_mode) == 0o600
    checked = json.loads(subprocess.check_output([args.baseline, "check", archive], text=True))
    assert checked["files_verified"] == 4
    assert packed["files"] == 4 and packed["sample_count"] > 0
    return dict(method=method, stages=stages,
                wall_s=sum(phase["wall_s"] for phase in stages.values()),
                process_cpu_s=sum(phase["process_cpu_s"] for phase in stages.values()),
                syscr=sum(phase["proc_io"]["syscr"] for phase in stages.values()) if all(
                    phase["proc_io"] for phase in stages.values()) else None,
                rchar=sum(phase["proc_io"]["rchar"] for phase in stages.values()) if all(
                    phase["proc_io"] for phase in stages.values()) else None,
                packed=packed, archive_sha256=digest(archive), sidecar_sha256=digest(sidecar),
                archive_bytes=archive.stat().st_size, sidecar_bytes=sidecar.stat().st_size,
                independently_decoded_files=checked["files_verified"]), archive, sidecar


def control(args, root, probe):
    manifest, cases = fixture(root / "fixture", args.inventory, False)
    tree = Path(cases[0]["root"])
    first = sorted(cases[0]["files"])[0]
    target = tree / first
    dest = root / "public"
    controls = {}

    def reject(label, diagnostic, env=None, *, has_collision=False, output=None):
        output = dest if output is None else output
        proc = subprocess.run([args.combined, "create-indexed-pair", manifest, output],
                              capture_output=True, text=True, timeout=60, env=env)
        assert proc.returncode == 1 and diagnostic in proc.stderr, proc.stderr
        assert not list(root.glob(".anton-pair-*"))
        if has_collision:
            assert [path.name for path in output.iterdir()] == ["sentinel"]
            assert (output / "sentinel").read_text() == "keep\n"
            shutil.rmtree(output)
        else:
            assert not output.exists() and not output.is_symlink()
        controls[label] = dict(exit_code=proc.returncode, removed_staging=True,
                               destination_preserved=has_collision, expected_diagnostic=diagnostic)

    with target.open("r+b") as stream:
        first_byte = stream.read(1)
        stream.seek(0)
        stream.write(bytes([first_byte[0] ^ 1]))
    reject("inventory_hash_mismatch", "inventory entry changed")
    with target.open("r+b") as stream:
        stream.write(first_byte)

    alias = root / "hardlink"
    os.link(target, alias)
    reject("hard_link", "expected an independent regular file")
    alias.unlink()

    moved = root / "moved"
    target.rename(moved)
    target.symlink_to(moved)
    reject("artifact_symlink", "Too many levels")
    target.unlink()
    moved.rename(target)

    os.setxattr(target, "user.qualification", b"test")
    reject("unsupported_xattr", "ACL or extended attributes require native retention")
    os.removexattr(target, "user.qualification")

    target.chmod(0o4640)
    reject("special_mode_bits", "special mode bits")
    target.chmod(0o640)
    inside = tree / "not-published"
    reject("destination_inside_source", "destination is inside a source tree", output=inside)

    original_manifest = manifest.read_bytes()
    manifest.write_text(json.dumps(dict(groups=[cases[0], cases[0]])))
    reject("aliased_source_root", "overlapping source roots")
    manifest.write_bytes(original_manifest)

    dest.mkdir()
    (dest / "sentinel").write_text("keep\n")
    reject("existing_destination", "destination exists", has_collision=True)

    env = os.environ | {"LD_PRELOAD": str(probe), "ANTON_PROBE_SOURCE": str(target)}
    reject("metadata_mutated_after_source_read", "source changed during read", env)
    target.chmod(0o640)
    reject("destination_created_mid_capture", "publish archive and metadata together",
           env | {"ANTON_PROBE_DEST": str(dest)}, has_collision=True)
    return controls


def metrics(pairs):
    result = {}
    for field in ("wall_s", "process_cpu_s", "syscr", "rchar"):
        by_arm = [{row["method"]: row[field] for row in block} for block in pairs]
        if any(value is None for block in by_arm for value in block.values()):
            result[field] = None
            continue
        separate = [row["separate"] for row in by_arm]
        combined = [row["combined"] for row in by_arm]
        differences = [b - a for a, b in zip(separate, combined, strict=True)]
        result[field] = dict(separate_median=statistics.median(separate), combined_median=statistics.median(combined),
                             paired_combined_minus_separate=differences, paired_median_delta=statistics.median(differences))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "baseline", "combined", "checkpoint", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve(strict=name != "output"))
    assert not args.output.exists()
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_OPTIONAL_LOCKS="0")

    record = dict(state="complete", frozen_head=HEAD, kernel=os.uname().release, pairs=[],
                  private_inventory_sha256=digest(args.inventory), runner_sha256=digest(Path(__file__)),
                  race_probe_sha256=digest(HERE / "race-probe.c"),
                  patch_sha256=digest(HERE / "single-pass.patch"),
                  binaries={key: digest(getattr(args, key)) for key in ("baseline", "combined", "checkpoint")})
    with tempfile.TemporaryDirectory(prefix="single-metadata-", dir=args.scratch) as tmp:
        lab = Path(tmp)
        manifest, cases = fixture(lab / "sources", args.inventory)
        start = source_state(cases)
        total_bytes = sum(spec["bytes"] for group in cases for spec in group["files"].values())
        assert 12 * MIB <= total_bytes <= 40 * MIB
        record.update(logical_source_bytes=total_bytes, files=4, trees=2)
        expected = None
        for number, order in enumerate(ORDER, 1):
            block = []
            for method in order:
                root = lab / f"pair-{number}-{method}"
                root.mkdir()
                trial, archive, side = sample(args, root, method, manifest, cases)
                reference = (archive.read_bytes(), side.read_bytes())
                if expected is None:
                    expected = reference
                assert reference == expected
                block.append(trial)
                assert source_state(cases) == start
                print(number, method, round(trial["wall_s"], 3), flush=True)
            record["pairs"].append(block)
        probe = lab / "race-probe.so"
        subprocess.run(["cc", "-shared", "-fPIC", "-O2", HERE / "race-probe.c", "-o", probe, "-ldl"],
                       check=True, timeout=30)
        root = lab / "control"
        root.mkdir()
        record["rejection_controls"] = control(args, root, probe)
    assert not lab.exists()
    record.update(pair_order=ORDER, byte_identical_archive_and_sidecar=True, scratch_removed=True,
                  git_worktrees_and_source_attributes_unchanged=True, summary=metrics(record["pairs"]))
    with args.output.open("x") as out:
        json.dump(record, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
