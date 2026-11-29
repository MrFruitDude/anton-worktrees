"""Compare auto and max restic on the full mixed Anton Cargo artifact corpus."""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import tempfile
import time

RESTIC_BINARY = "c109579d3a1a4d26094bef5400ac5645fceb1043414c05f51b8fb48272001c72"


def sha(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sizes(directory):
    counts = defaultdict(lambda: {"regular_files": 0, "file_bytes": 0, "allocated_bytes": 0})
    counts["."]["allocated_bytes"] = directory.stat().st_blocks * 512
    for path in directory.rglob("*"):
        s = path.lstat()
        assert stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)
        name = path.relative_to(directory).parts[0]
        counts[name]["allocated_bytes"] += s.st_blocks * 512
        if stat.S_ISREG(s.st_mode):
            counts[name]["regular_files"] += 1
            counts[name]["file_bytes"] += s.st_size
    totals = {key: sum(c[key] for c in counts.values()) for key in next(iter(counts.values()))}
    return {"totals": totals, "by_tree": dict(counts)}


def stage(base, inventory):
    corpus = base / "corpus"
    expected = {}
    for index, group in enumerate(inventory["groups"]):
        root = Path(group["root"])
        for rel, row in sorted(group["files"].items()):
            rel = Path(rel)
            assert not rel.is_absolute() and ".." not in rel.parts
            output = corpus / f"tree-{index:02}" / rel
            output.parent.mkdir(parents=True, exist_ok=True)
            input_path = root / rel
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME
            with os.fdopen(os.open(input_path, flags), "rb") as source, output.open("xb") as dest:
                before = os.fstat(source.fileno())
                shutil.copyfileobj(source, dest, 1 << 20)
                after = os.fstat(source.fileno())
                assert (before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            assert output.stat().st_size == row["bytes"] and sha(output) == row["sha256"]
            os.chmod(output, 0o444)
            expected[output.relative_to(corpus)] = row
    assert len(expected) == inventory["copies"]
    return corpus, expected


def drop_staged_cache(corpus, manifest):
    # Each staged file is synced individually; this never drops host-wide caches.
    for relative in manifest:
        with (corpus / relative).open("rb") as stream:
            os.fsync(stream.fileno())
            os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def verify_restore(destination, manifest):
    dirs = list(destination.rglob("corpus"))
    assert len(dirs) == 1, dirs
    root = dirs[0]
    found = {p.relative_to(root) for p in root.rglob("*") if p.is_file()}
    assert found == set(manifest)
    total = 0
    for relative, truth in manifest.items():
        path = root / relative
        info = path.stat()
        assert info.st_size == truth["bytes"] and sha(path) == truth["sha256"]
        total += info.st_size
    return {"files": len(found), "logical_bytes": total}


def measured(args, cwd, env):
    with tempfile.TemporaryFile(dir=cwd) as stdout, tempfile.TemporaryFile(dir=cwd) as stderr:
        started = time.monotonic()
        child = subprocess.Popen(args, cwd=cwd, env=env, stdout=stdout, stderr=stderr)
        _, raw, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(raw)
        wall = time.monotonic() - started
        stdout.seek(0)
        stderr.seek(0)
        out, err = stdout.read().decode(), stderr.read().decode()
        if child.returncode:
            raise RuntimeError(f"restic {child.returncode}: {out}\n{err}")
        return dict(wall_seconds=wall, cpu_seconds=usage.ru_utime + usage.ru_stime,
                    peak_rss_KiB=usage.ru_maxrss), out, err


def trial(base, binary, corpus, manifest, mode):
    sandbox = base / mode
    sandbox.mkdir()
    repository = sandbox / "repository"
    password = sandbox / "password"
    fd = os.open(password, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(secrets.token_urlsafe(48)+"\n")
    (sandbox/"home").mkdir()
    env = {"HOME": str(sandbox/"home"), "PATH": "/usr/bin:/bin", "LC_ALL": "C",
           "TMPDIR": str(sandbox), "TZ": "UTC"}
    recipe = [str(binary), "--repo", str(repository), "--password-file", str(password),
              "--no-cache", "--compression", mode]
    row = {"compression": mode}
    row["initialize"], _, _ = measured(recipe+["init", "--repository-version", "2"], base, env)

    drop_staged_cache(corpus, manifest)
    row["backup"], lines, _ = measured(
        recipe+["backup", "--json", "--host", "fixture", "corpus"], base, env)
    summary, = (item for line in lines.splitlines() if (item := json.loads(line))["message_type"] == "summary")
    assert summary["total_files_processed"] == len(manifest)
    assert summary["total_bytes_processed"] == sum(record["bytes"] for record in manifest.values())
    row["backup_summary"] = summary
    row["repository"] = sizes(repository)
    row["check"], _, _ = measured(recipe+["check", "--read-data"], base, env)
    destination = sandbox / "restored"
    row["restore"], _, _ = measured(recipe+["restore", summary["snapshot_id"],
                "--target", str(destination)], base, env)
    row["independent_restore_sha256_verification"] = verify_restore(destination, manifest)
    return row


def persist(path, value):
    temporary = path.with_suffix(".in-progress")
    temporary.write_text(json.dumps(value, indent=2)+"\n")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("restic", "inventory", "output", "scratch"):
        parser.add_argument("--" + name, required=True, type=Path)
    a = parser.parse_args()
    binary = a.restic.resolve(strict=True)
    assert sha(binary) == RESTIC_BINARY
    assert [line.split(":", 1)[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"]
    assert Path("/proc/net/route").read_text().count("\n") <= 1
    inventory = json.loads(a.inventory.read_text())
    result = {"state": "RUNNING", "version": subprocess.check_output(
        [binary,"version"],text=True).strip(),
        "binary_sha256": RESTIC_BINARY, "inventory_sha256": sha(a.inventory),
        "runner_sha256": sha(Path(__file__)), "host_filesystem": subprocess.check_output(["findmnt","-T",str(a.scratch),"-no","FSTYPE"], text=True).strip(),
        "network": "Linux isolated namespace, loopback only and no routes",
        "initial_cache": "each staged file fsync and POSIX_FADV_DONTNEED before backup",
        "runs": []}
    with tempfile.TemporaryDirectory(dir=a.scratch, prefix="anton-restic-") as temp:
        base = Path(temp)
        corpus, expected = stage(base, inventory)
        print(f"staged and verified {len(expected)} artifact copies", flush=True)
        for mode in ("auto", "max"):
            print("start",mode,flush=True)
            result["runs"].append(trial(base, binary, corpus, expected, mode))
            persist(a.output, result)
    result["state"] = "COMPLETE"
    persist(a.output, result)


if __name__ == "__main__":
    main()
