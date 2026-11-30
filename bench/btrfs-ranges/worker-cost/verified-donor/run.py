"""Two reversed pairs of actual RC7 seed builds, on isolated Btrfs devices."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import zlib
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if HERE != Path("/bench"):
    sys.path[:0] = [str(HERE.parents[2]), str(HERE.parents[1] / "aligned-git-pack")]
import capacity as cap
import device_io as device
# Compare extent tuples only. For a compressed extent the FIEMAP length is logical.
cap.INVALID_MAPPING &= ~0x8  # FIEMAP_EXTENT_ENCODED

ROOT = Path("/fixture")
GIT = "/usr/bin/git"
RELEASE = "/usr/bin/anton-rc7"
CANDIDATE = "/usr/bin/strata-worktrees"
FUSED = "/usr/bin/strata-fused"
STREAM = "/usr/bin/strata-stream"
REPAIRED = "/usr/bin/strata-repaired"
BASE = "38746761fb885b465e1df94e111166f3e50d8563"
RC7_SHA = "7f049ffd96d279f90ccb750d467e9d66d20f167b67bc6661befbf148a371af07"
BUNDLE = "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
COMMIT = "81adb3dd7b0da1d9ccdd0f2fadd6af308a50c974"
TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
ORDERS = (("release", "verified"), ("verified", "release"))


def command(env, *argv):
    process = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
    if process.returncode:
        raise RuntimeError(f"{argv[1]} exited {process.returncode}: {process.stderr.decode(errors='replace')}")
    return process


def git(env, repo, *args):
    return command(env, GIT, "-C", repo, *args).stdout


def environment(path):
    home = path / "home"
    home.mkdir()
    return dict(HOME=str(home), STRATA_HOME=str(path / "state"), STRATA_TRACE=str(path / "trace"),
                PATH="/usr/bin:/bin", LC_ALL="C", TMPDIR=str(home), GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL="/dev/null", GIT_OPTIONAL_LOCKS="0",
                GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
                STRATA_VERIFIED_DONOR_TRACE="1")


def warm(env, binary):
    reply = command(env, binary, "warm")
    details = [json.loads(line) for line in reply.stdout.splitlines()]
    receipts = [json.loads(line.removeprefix(b"verified-donor "))
                for line in reply.stderr.splitlines() if line.startswith(b"verified-donor ")]
    manifests = list(Path(env["STRATA_HOME"]).rglob("index.sha256"))
    assert len(details) == 1 and len(receipts) <= 1, (details, reply.stderr)
    assert len(manifests) == bool(details[0]["warm"]), (details, reply.stderr.decode(errors="replace"))
    return (manifests[0].parent / "tree" if manifests else None), (receipts[0] if receipts else None)


def counts():
    allocation = cap.allocation(ROOT)
    return allocation, device.linux_stats(Path("/sys/block/vdb/stat").read_text())


def phase(before, task):
    def usage():
        scopes = (resource.getrusage(scope) for scope in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
        return sum(value.ru_utime + value.ru_stime for value in scopes)

    cpu, start = usage(), time.monotonic_ns()
    result = task()
    elapsed, cpu = time.monotonic_ns() - start, usage() - cpu
    after = counts()
    return result, after, dict(command_ms=elapsed / 1e6, cpu_ms=cpu * 1000,
                               through_syncfs_ms=(time.monotonic_ns() - start) / 1e6,
                               block_io=device.delta(before[1], after[1]), allocated=after[0],
                               allocation_delta={kind: val - before[0][kind] for kind, val in after[0].items()})


def framed(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def native_batch(env, repo, oids):
    oids = sorted(set(oids))
    size, missing = 0, 0
    with tempfile.TemporaryFile(dir=env["TMPDIR"]) as input_file:
        input_file.write(b"".join(oid.encode() + b"\n" for oid in oids))
        input_file.seek(0)
        with subprocess.Popen([GIT, "-C", repo, "cat-file", "--batch"], env=env,
                              stdin=input_file, stdout=subprocess.PIPE) as child:
            for oid in oids:
                header = child.stdout.readline().split()
                assert header and header[0].decode() == oid
                if header[1:] == [b"missing"]:
                    missing += 1
                    continue
                assert len(header) == 3 and header[1] == b"blob"
                blob_size = int(header[2])
                data = child.stdout.read(blob_size)
                assert len(data) == blob_size and framed(data) == oid and child.stdout.read(1) == b"\n"
                size += blob_size
            assert child.stdout.read() == b"" and child.wait(timeout=15) == 0
    return dict(objects=len(oids), logical_payload_bytes=size, missing_objects=missing)


def tree(env, repo):
    result = []
    for row in git(env, repo, "ls-tree", "-rz", "HEAD").split(b"\0"):
        if row:
            descriptor, name = row.split(b"\t", 1)
            mode, kind, oid = descriptor.decode().split()
            assert kind == "blob"
            result.append((mode, oid, os.fsdecode(name)))
    return result


def payload(path, mode):
    if mode == "120000":
        assert path.is_symlink()
        return os.fsencode(os.readlink(path))
    assert path.is_file() and not path.is_symlink()
    assert bool(path.stat().st_mode & 0o111) == (mode == "100755")
    return path.read_bytes()


def verify(env, repo, seed, linked, paths):
    oracle = ROOT / "oracle"
    git(env, repo, "worktree", "add", "--quiet", "--detach", oracle, "HEAD")
    assert git(env, linked, "ls-files", "--stage", "-z") == git(env, oracle, "ls-files", "--stage", "-z")
    assert git(env, linked, "rev-parse", "HEAD") == git(env, oracle, "rev-parse", "HEAD")
    checked_bytes, mapped = 0, 0
    edit = None
    for mode, oid, name in paths:
        expected = payload(oracle / name, mode)
        assert expected == payload(seed / name, mode) == payload(linked / name, mode)
        assert framed(expected) == oid
        checked_bytes += len(expected)
        if mode == "100644" and len(expected) >= 65536:
            left, right = [cap.maps(base / name) for base in (repo, seed)]
            mapped += int(bool(left) and left == right)
        if expected and mode == "100644" and "/" not in name and edit is None:
            edit = name
    assert git(env, repo, "fsck", "--full", "--strict") == b""
    target = linked / edit
    original, attr = target.read_bytes(), target.stat()
    with target.open("r+b") as stream:
        stream.write(bytes([original[0] ^ 1]))
    os.utime(target, ns=(attr.st_atime_ns, attr.st_mtime_ns))
    assert git(env, linked, "status", "--porcelain") == os.fsencode(f" M {edit}\n")
    assert all((base / edit).read_bytes() == original for base in (repo, seed, oracle))
    return dict(checked_paths=len(paths), checked_bytes=checked_bytes,
                mapped_source_seed_exact_paths_ge_64KiB=mapped,
                seed_index_sha256=cap.sha(seed.parent / "index"), native_strict_fsck=True,
                seed_hit_clean_then_restored_mtime_edit_detected=True,
                source_and_peer_isolated=True)


def controls(binary, arm):
    def fixture(name, files, executable=None):
        root = ROOT / name
        root.mkdir()
        env = environment(root)
        repo = root / "source"
        repo.mkdir()
        git(env, repo, "init", "-qb", "main")
        for name, data in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if executable:
            (repo / executable).chmod(0o755)
        git(env, repo, "add", "-A")
        git(env, repo, "commit", "-qm", "Fixture")
        command(env, binary, "register", repo)
        return env, repo

    rng = random.Random(712)
    files = {name: rng.randbytes(65536)
             for name in ("clean", "dirty", "missing", "sparse", "symlink", "exec")}
    raw = b"fixed canonical text\n" * 4000
    crlf = raw.replace(b"\n", b"\r\n")
    binary_bytes = b"\0\r" + rng.randbytes(65536)
    env, repo = fixture("guards", files | {
        "convert.txt": raw, "auto-lf.txt": raw, "canonical-crlf.txt": crlf,
        "binary.dat": binary_bytes, "nested/example.txt": raw,
        "nested/.gitattributes": b"*.txt text eol=crlf\n",
        ".gitattributes": b"convert.txt text eol=crlf\n"
                          b"auto-lf.txt text=auto eol=lf\n"
                          b"canonical-crlf.txt text=auto eol=lf\n"
                          b"binary.dat text=auto eol=lf\n"}, "exec")
    raw_oid = git(env, repo, "hash-object", "-w", "--no-filters", "canonical-crlf.txt").decode().strip()
    assert raw_oid == framed(crlf)
    git(env, repo, "update-index", "--cacheinfo", f"100644,{raw_oid},canonical-crlf.txt")
    git(env, repo, "commit", "-qm", "Retain raw CRLF in the target object")
    (repo / ".gitattributes").unlink()
    (repo / "nested/.gitattributes").unlink()
    (repo / "dirty").write_bytes(bytes([files["dirty"][0] ^ 1]) + files["dirty"][1:])
    (repo / "missing").unlink()
    (repo / "symlink").unlink()
    (repo / "symlink").symlink_to("clean")
    (repo / "sparse").unlink()
    with (repo / "sparse").open("wb") as stream:
        stream.truncate(65536)
    assert (repo / "convert.txt").read_bytes() == raw
    seed, receipt = warm(env, binary)
    assert seed is not None
    for name, data in files.items():
        assert (seed / name).read_bytes() == data and not (seed / name).is_symlink()
    assert (seed / "exec").stat().st_mode & 0o111 and (seed / "convert.txt").read_bytes() == crlf
    assert (seed / "auto-lf.txt").read_bytes() == raw
    assert (seed / "canonical-crlf.txt").read_bytes() == crlf
    assert (seed / "nested/example.txt").read_bytes() == crlf
    assert (seed / "binary.dat").read_bytes() == binary_bytes
    if arm != "release":
        assert receipt["mismatch"] == 1 and receipt["attributed"] == 2, receipt
        assert receipt["content_guard"] == receipt["verified"] == 2, receipt
    else:
        assert receipt is None

    for label, key, value, expected in (("autocrlf", "core.autocrlf", "true", crlf),
                                        ("eol", "core.eol", "crlf", raw)):
        ce, source = fixture(label, {"text": raw})
        git(ce, source, "config", key, value)
        configured_seed, stats = warm(ce, binary)
        assert configured_seed and stats is None and (configured_seed / "text").read_bytes() == expected

    data = rng.randbytes(65536)
    me, source = fixture("missing-object", {"raw": data})
    oid = framed(data)
    loose = source / ".git/objects" / oid[:2] / oid[2:]
    assert loose.is_file()
    loose.unlink()
    preflight = native_batch(me, source, [oid])
    assert preflight["missing_objects"] == 1
    broken_seed, _ = warm(me, binary)
    if arm == "verified":
        assert broken_seed and (broken_seed / "raw").read_bytes() == data
    else:
        assert broken_seed is None
    if arm in {"checked", "fused", "stream", "repaired"}:
        # Restore the expected pathname with a well-formed zlib stream whose
        # bytes and Git blob ID differ from the expected object.
        wrong = bytes([data[0] ^ 1]) + data[1:]
        loose.write_bytes(zlib.compress(f"blob {len(wrong)}\0".encode() + wrong))
        corrupt_seed, _ = warm(me, binary)
        assert corrupt_seed is None
        assert not list(Path(me["STRATA_HOME"]).rglob("tree"))
        longer = data + b"wrong length"
        loose.write_bytes(zlib.compress(f"blob {len(longer)}\0".encode() + longer))
        corrupt_seed, _ = warm(me, binary)
        assert corrupt_seed is None and not list(Path(me["STRATA_HOME"]).rglob("tree"))

    resized = None
    if arm in {"fused", "stream", "repaired"}:
        labels = ("nested/grown file", "truncated", "past-lower-bound", "past-upper-bound")
        lengths = (8192, 131072, 1024, (16 << 20) + 1)
        originals = {name: rng.randbytes(size) for name, size in zip(labels, lengths)}
        se, sr = fixture("size-changes", originals)
        for name in labels:
            (sr / name).write_bytes(b"x" * 65536)
        before = git(se, sr, "ls-files", "--stage", "-z")
        clean, witness = warm(se, binary)
        resized = clean is not None
        if clean:
            assert witness["mismatch"] == 4 and witness["fallback"] == 4 and witness["verified"] == 0
            assert all((clean / name).read_bytes() == data for name, data in originals.items())
        assert all((sr / name).read_bytes() == b"x" * 65536 for name in labels)
        assert before == git(se, sr, "ls-files", "--stage", "-z")
        assert resized == (arm in {"stream", "repaired"})
    return dict(rejects_wrong_sized_corrupt_blob=arm in {"checked", "fused", "stream", "repaired"},
                resized_dirty_files_warmed=resized, dirty_missing_sparse_symlink_and_executable_native=True,
                cached_root_and_nested_attributes_forced_crlf=True, clean_verified_donor=receipt is not None,
                identity_lf_and_native_raw_crlf_and_binary=True,
                autocrlf_and_eol_config_delegated=True,
                native_batch_detected_missing=True, seed_published_without_blob=broken_seed is not None,
                rejects_wrong_framed_hash_without_publication=True if arm in {"checked", "fused", "stream", "repaired"} else None)


def trial(arm, pair):
    binary = {"release": RELEASE, "verified": CANDIDATE, "checked": CANDIDATE, "fused": FUSED, "stream": STREAM,
              "repaired": REPAIRED}[arm]
    binary_sha256 = cap.sha(Path(binary))
    env = environment(ROOT)
    repo, linked = ROOT / "source", ROOT / "linked"
    empty = counts()
    git(env, ROOT, "clone", "-q", "-b", "main", "/fixture.bundle", repo)
    assert git(env, repo, "rev-parse", "HEAD").decode().strip() == COMMIT
    assert git(env, repo, "rev-parse", "HEAD^{tree}").decode().strip() == TREE
    contents = tree(env, repo)
    assert len(contents) == 6001
    git(env, repo, "config", "gc.auto", "0")
    command(env, binary, "register", repo)
    source = counts()
    (seed, receipt), seeded, timing = phase(source, lambda: warm(env, binary))
    assert seed is not None and (receipt is not None) == (arm != "release")
    assert command(env, "btrfs", "property", "get", "-ts", seed, "ro").stdout.strip() == b"ro=true"
    if receipt:
        ids = receipt.pop("accepted_oids")
        assert receipt["verified"] == len(ids) > 0
        assert len(contents) == receipt["verified"] + receipt["fallback"]

    def checkout():
        command(env, binary, "dispatch", GIT, "-C", repo,
                "worktree", "add", "--detach", linked, "HEAD")
        assert Path(env["STRATA_TRACE"]).read_text().splitlines().count("seed-hit") == 1
        assert git(env, linked, "status", "--porcelain") == b""

    _, finished, create = phase(seeded, checkout)
    full = {kind: value - empty[0][kind] for kind, value in finished[0].items()}
    validation = None
    if arm == "verified":
        result, _, validation = phase(finished, lambda: native_batch(env, repo, ids))
        assert result["missing_objects"] == 0
        validation.update(result)
    return dict(arm=arm, pair=pair, kernel=os.uname().release, git=git(env, repo, "--version").decode().strip(),
                binary_sha256=binary_sha256, empty=empty[0], registered_checkout=source[0], warm=timing,
                seed_hit_and_first_status=create, final_retained=full, donor=receipt,
                separate_object_validation_after_checkout=validation,
                proof=verify(env, repo, seed, linked, contents),
                guards=controls(binary, arm) if pair == 0 else None)


def guest():
    assert os.getpid() == 1 and Path("/strata-bench-vm").is_file()
    libc = ctypes.CDLL(None, use_errno=True)
    os.environ["PATH"] = "/usr/bin:/bin"

    def mount(source, target, fs, flags=0, options=None):
        if libc.mount(source, target, fs, ctypes.c_ulong(flags), options):
            raise OSError(ctypes.get_errno(), os.fsdecode(target))

    try:
        mount(b"proc", b"/proc", b"proc")
        mount(b"sysfs", b"/sys", b"sysfs")
        if not Path("/dev/vdb").exists():
            mount(b"devtmpfs", b"/dev", b"devtmpfs")
        mount(b"/dev/vdb", b"/fixture", b"btrfs", 1024, b"compress=zstd:3")
        os.chown(ROOT, 1000, 1000)
        raw = subprocess.check_output([sys.executable, __file__, "--trial"], user=1000, group=1000,
                                      extra_groups=[], text=True, stdin=subprocess.DEVNULL)
        assert libc.umount(b"/fixture") == 0
        print("STRATARESULT " + raw.strip(), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        libc.reboot(0x4321fedc)


def host():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("bundle", "release", "binary", "qemu", "bios-dir", "kernel", "parent", "output"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument("--checked", action="store_true", help="Compare one pair with native object validation")
    parser.add_argument("--fused-binary", type=Path, help="Compare the checked --binary with a fused verifier")
    newer = parser.add_mutually_exclusive_group()
    newer.add_argument("--repaired-binary", type=Path, help="Compare --fused-binary with its size mismatch fix")
    newer.add_argument("--stream-binary", type=Path, help="Compare --fused-binary with a single-read verifier")
    args = parser.parse_args()
    if (args.stream_binary or args.repaired_binary) and not args.fused_binary:
        parser.error("the comparison needs --fused-binary")
    if args.checked and args.fused_binary:
        parser.error("--checked selects the released versus checked pair")
    orders = (("release", "checked"),) if args.checked else ORDERS
    hashes = {"release": cap.sha(args.release), "verified": cap.sha(args.binary)}
    if args.fused_binary:
        orders = (("checked", "fused"), ("fused", "checked"))
        hashes["fused"] = cap.sha(args.fused_binary)
    if args.stream_binary:
        orders = (("fused", "stream"), ("stream", "fused"))
        hashes["stream"] = cap.sha(args.stream_binary)
    if args.repaired_binary:
        orders = (("fused", "repaired"), ("repaired", "fused"))
        hashes["repaired"] = cap.sha(args.repaired_binary)
    assert len(set(hashes.values())) == len(hashes), "comparison binaries must differ"
    hashes["checked"] = hashes["verified"]
    assert not args.output.exists() and hashes["release"] == RC7_SHA and cap.sha(args.bundle) == BUNDLE
    args.git = Path(GIT)
    args.files, args.bytes, args.worktrees, args.pairs = 6001, None, 1, len(orders)
    args.seed, args.idle, args.source_sha256 = None, None, BUNDLE
    create_disk, run, original_metadata = device.create_disk, subprocess.run, device.metadata

    def stage(path, size, *fmt):
        if path.name == "root.ext4":
            root = Path(fmt[-1])
            shutil.copy2(__file__, root / "bench/verified_donor.py")
            shutil.copy2(cap.__file__, root / "bench/capacity.py")
            shutil.copy2(args.bundle, root / "fixture.bundle")
            device.stage_binary(root, args.release, RELEASE)
            if args.fused_binary:
                device.stage_binary(root, args.fused_binary, FUSED)
            if args.stream_binary:
                device.stage_binary(root, args.stream_binary, STREAM)
            if args.repaired_binary:
                device.stage_binary(root, args.repaired_binary, REPAIRED)
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/verified_donor.py --guest\n")
        create_disk(path, size, *fmt)

    def boot(argv, *rest, **options):
        if str(argv[0]) == str(args.qemu):
            argv = list(argv)
            argv[argv.index("-m") + 1] = "3072"
            options["stdin"] = subprocess.DEVNULL
        return run(argv, *rest, **options)

    def metadata(args, _):
        return original_metadata(args, "RC7 warm on fresh two-vCPU networkless Btrfs compress=zstd:3 guests") | dict(
            status="RUNNING", release_binary_sha256=RC7_SHA, release_source=BASE,
            checked_binary_sha256=hashes["checked"] if args.checked or args.fused_binary else None,
            fused_binary_sha256=hashes.get("fused"),
            stream_binary_sha256=hashes.get("stream"),
            repaired_binary_sha256=hashes.get("repaired"),
            bundle_commit=COMMIT, bundle_tree=TREE, orders=orders)

    def validate(report):
        rows = report["runs"]
        assert [(r["pair"], r["arm"]) for r in rows] == [
            (pair, arm) for pair, order in enumerate(orders) for arm in order]
        assert all(r["proof"]["native_strict_fsck"] for r in rows)
        assert all(r["binary_sha256"] == hashes[r["arm"]] for r in rows)
        assert len({r["proof"]["seed_index_sha256"] for r in rows}) == 1
        report["status"] = "COMPLETE"
        device.save(args.output, report)

    with (patch.object(device, "create_disk", stage), patch.object(device, "metadata", metadata),
          patch.object(device, "order", lambda _: [(i, arm) for i, order in enumerate(orders) for arm in order]),
          patch.object(device, "validate", validate), patch.object(subprocess, "run", boot)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        values = dict(row.split("=", 1) for row in Path("/proc/cmdline").read_text().split() if "=" in row)
        os.umask(0o022)
        print(json.dumps(trial(values["strata_arm"], int(values["strata_pair"]))))
    else:
        host()
