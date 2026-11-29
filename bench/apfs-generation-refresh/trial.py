"""Test a pinned-inode APFS data-generation proof during Git's own first refresh."""

import argparse
from contextlib import ExitStack
import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import resource
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time

GIT = "/opt/homebrew/bin/git"
ATTRS = struct.pack("=HH5I", 5, 0, 0x80080000, 0, 0, 0, 0)
LIB = ctypes.CDLL(None, use_errno=True)
ORDERS = (
    ("git", "alpha4", "matched", "proof"),
    ("alpha4", "proof", "git", "matched"),
    ("proof", "matched", "alpha4", "git"),
    ("matched", "git", "proof", "alpha4"),
)


def generation(fd):
    buf = ctypes.create_string_buffer(28)
    if LIB.fgetattrlist(fd, ATTRS, buf, len(buf), 0x20):
        return 0
    words = struct.unpack("=7I", buf.raw)
    return words[6] if words[:2] == (28, 0x80080000) else 0


def cpu():
    own = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return sum(i.ru_utime + i.ru_stime for i in (own, children))


def measured(fn):
    before = cpu()
    start = time.monotonic_ns()
    out = fn()
    return out, dict(
        ms=(time.monotonic_ns() - start) / 1e6, cpu_ms=(cpu() - before) * 1000
    )


def cmd(args, env, cwd=None):
    res = subprocess.run(args, env=env, cwd=cwd, capture_output=True, timeout=240)
    if res.returncode:
        raise RuntimeError((args, res.stderr[-600:]))
    return res.stdout


def data_oid(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).digest()


def tree(repo, env):
    rows = {}
    for row in cmd([GIT, "-C", repo, "ls-tree", "-rzl", "HEAD"], env).split(b"\0"):
        if not row:
            continue
        fields, name = row.split(b"\t", 1)
        mode, kind, oid, size = fields.split()
        if kind != b"blob":
            raise RuntimeError("fixture contains a non-blob")
        rows[name] = mode, bytes.fromhex(oid.decode()), int(size)
    return rows


def verify_tree(dest, rows):
    for name, (mode, oid, _) in rows.items():
        p = dest / os.fsdecode(name)
        meta = p.lstat()
        if mode == b"120000":
            assert stat.S_ISLNK(meta.st_mode)
            data = os.fsencode(os.readlink(p))
        else:
            assert stat.S_ISREG(meta.st_mode) and bool(meta.st_mode & 0o100) == (
                mode == b"100755"
            )
            data = p.read_bytes()
        assert data_oid(data) == oid


def verify_seed(seed, rows):
    allow = {}
    possible = [
        (name, oid, size)
        for name, (mode, oid, size) in rows.items()
        if mode in (b"100644", b"100755") and size >= 65536
    ]
    for name, oid, size in sorted(possible, key=lambda x: (-x[2], x[0]))[:256]:
        # Authorization to skip the raw-content hash is established once on the sealed seed.
        data = (seed / os.fsdecode(name)).read_bytes()
        if data_oid(data) == oid:
            allow[name] = oid, size, (b"\r" not in data)
    return allow


class Broker:
    def __init__(self, folder, allow, tree_id):
        self.socket = socket.socket(socket.AF_UNIX)
        self.path = folder / "capture.sock"
        self.receipt = folder / "receipt.bin"
        self.socket.bind(str(self.path))
        self.socket.listen()
        self.allow = allow
        self.tree_id = tree_id
        self.held = []

    def capture(self):
        with (
            self.socket.accept()[0] as client,
            client.makefile("rb", buffering=0) as raw,
        ):

            def read(n):
                buf = bytearray()
                while len(buf) < n:
                    part = raw.read(n - len(buf))
                    if not part:
                        raise EOFError("incomplete request")
                    buf.extend(part)
                return bytes(buf)

            n = struct.unpack("<I", read(4))[0]
            assert 0 < n <= 16384
            private = Path(os.fsdecode(read(n)))
            assert read(40) == self.tree_id and private.name == "prepared"
            start = time.monotonic_ns()
            records = bytearray(b"ANTGEN01")
            for name, (oid, length, cr_free) in self.allow.items():
                fd = os.open(private / os.fsdecode(name), os.O_RDONLY | os.O_NOFOLLOW)
                self.held.append(fd)
                info = os.fstat(fd)
                assert stat.S_ISREG(info.st_mode) and info.st_size == length
                gen = generation(fd)
                if gen:
                    records += (
                        struct.pack(
                            "<IQQQIB20s",
                            len(name),
                            length,
                            info.st_dev,
                            info.st_ino,
                            gen,
                            int(cr_free),
                            oid,
                        )
                        + name
                    )
            self.receipt.write_bytes(records)
            self.elapsed = (time.monotonic_ns() - start) / 1e6
            client.sendall(b"\1")

    def release(self):
        for fd in self.held:
            os.close(fd)
        self.held.clear()

    def close(self):
        self.release()
        self.socket.close()


def run(a, folder, case):
    home = folder / "home"
    home.mkdir()
    repo = folder / "repo"
    env = dict(
        HOME=str(home),
        PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        LANG="C",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_NOSYSTEM="1",
        STRATA_HOME=str(folder / "state"),
        STRATA_TRACE=str(folder / "trace"),
    )

    def git(*args):
        return cmd([GIT, "-C", repo, *args], env)

    if case == "source":
        cmd([GIT, "clone", "-q", "--no-local", a.fixture, repo], env)
    else:
        cmd([GIT, "init", "-q", "-b", "main", repo], env)
        for n in range(128):
            prefix = b"line one\r\nline two\r\n" if n == 1 else b""
            content = hashlib.shake_256(str(n).encode()).digest(131072 - len(prefix))
            (repo / f"file-{n:03}").write_bytes(prefix + content)
        git("add", ".")
        git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "one",
        )
    rows = tree(repo, env)
    tree_id = git("rev-parse", "HEAD^{tree}").strip()
    if case == "source":
        assert tree_id == b"b9fd7825cf27b09c946322d8f54d52884813154b"
    cmd([a.anton, "register", repo], env)
    warm, warm_cost = measured(lambda: cmd([a.anton, "warm"], env))
    assert any(json.loads(line).get("warm") for line in warm.splitlines())
    manifests = list((folder / "state").rglob("index.sha256"))
    assert len(manifests) == 1
    seed = manifests[0].parent / "tree"
    if a.streams:
        from certify import certify

        (cert, certified), validation = measured(lambda: certify(seed, rows))
        allow = {
            n: (oid, size, False)
            for n, (mode, oid, size) in rows.items()
            if mode in (b"100644", b"100755") and size
        }
        broker = None
    else:
        allow, validation = measured(lambda: verify_seed(seed, rows))
        certified = dict(files=len(allow), bytes=sum(v[1] for v in allow.values()))
        broker = Broker(folder, allow, tree_id)
    dest = folder / "worktree"
    audit = folder / "audit"
    # The custom Git is used only for status. Git registration is always performed by Homebrew Git.
    proof_env = dict(
        env,
        ANTON_PROBE_RECEIPT=str(broker.receipt) if broker else "",
        ANTON_PROBE_CERT=str(cert) if a.streams else "",
        ANTON_PROBE_LIBRARY=str(a.lib),
        ANTON_PROBE_AUDIT=str(audit),
    )

    def create(arm):
        opts = ["-C", repo, "worktree", "add", "--detach", dest, "HEAD"]
        if arm == "git":
            return None, measured(lambda: cmd([GIT, *opts], env))[1]
        proc_env = env
        binary = (
            a.capture_bin if not a.streams and arm in ("matched", "proof") else a.anton
        )
        trace = Path(env["STRATA_TRACE"])
        pre = trace.read_bytes() if trace.exists() else b""
        errors = []

        def serve():
            try:
                broker.capture()
            except BaseException as err:
                errors.append(err)

        if arm == "proof" and broker:
            proc_env = dict(env, ANTON_CAPTURE_SOCKET=str(broker.path))
            worker = threading.Thread(target=serve, daemon=True)
            worker.start()
        _, cost = measured(lambda: cmd([binary, "dispatch", GIT, *opts], proc_env))
        if arm == "proof" and broker:
            worker.join(5)
            assert not worker.is_alive() and not errors, errors
        assert trace.read_bytes() == pre + b"seed-hit\n"
        return broker.elapsed if arm == "proof" and broker else None, cost

    def status(arm, extra=()):
        audit.unlink(missing_ok=True)
        binary = a.git if arm in ("matched", "proof") else GIT
        current = proof_env if arm == "proof" else env
        out, timing = measured(
            lambda: cmd([binary, "-C", dest, *extra, "status", "--porcelain"], current)
        )
        counters = (
            tuple(map(int, audit.read_text().split())) if audit.exists() else (0, 0)
        )
        return out, timing, counters

    records = []
    try:
        for block in range(a.blocks):
            for arm in ORDERS[block % 4]:
                capture, creation = create(arm)
                out, first, (checks, hits) = status(arm)
                assert not out
                if arm == "proof":
                    assert hits > 0, (checks, hits)
                if broker:
                    broker.release()
                verify_tree(dest, rows)
                name = next(iter(allow))
                victim = dest / os.fsdecode(name)
                with victim.open("r+b") as f:
                    byte = f.read(1)
                    f.seek(0)
                    f.write(bytes([byte[0] ^ 1]))
                assert git("-C", dest, "status", "--porcelain")
                assert (
                    data_oid((repo / os.fsdecode(name)).read_bytes()) == allow[name][0]
                )
                git("worktree", "remove", "--force", dest)
                records.append(
                    dict(
                        arm=arm,
                        block=block + 1,
                        create=creation,
                        first_status=first,
                        capture_ms=capture,
                        raw_comparisons=checks,
                        proof_hits=hits,
                    )
                )
            print(case, "block", block + 1, flush=True)
        controls = []
        if case == "small":
            for mode in (
                "timestamp",
                "open_write",
                "mapped_write",
                "replace",
                "stage",
                "attributes",
                "chmod",
                "later_edit",
            ):
                capture, _ = create("proof")
                test = dest / ("file-001" if mode == "attributes" else "file-000")
                assert os.fsencode(test.name) in allow
                before = test.stat()
                with ExitStack() as keep:
                    if mode == "later_edit":
                        assert status("proof")[0] == b""
                        (dest / "file-005").write_bytes(b"staged unrelated")
                        git("-C", dest, "add", "file-005")
                    if mode == "attributes":
                        (dest / ".gitattributes").write_bytes(b"file-001 text\n")
                    elif mode == "chmod":
                        test.chmod(0o755)
                    else:
                        contents = test.read_bytes()
                        changed = bytes([contents[0] ^ 1]) + contents[1:]
                        if mode == "replace":
                            new = dest / "temp"
                            new.write_bytes(changed)
                            new.replace(test)
                        elif mode == "mapped_write":
                            f = keep.enter_context(test.open("r+b", buffering=0))
                            m = keep.enter_context(
                                mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_WRITE)
                            )
                            m[0] ^= 1
                        elif mode == "open_write":
                            f = keep.enter_context(test.open("r+b", buffering=0))
                            os.pwrite(f.fileno(), changed[:1], 0)
                        else:
                            test.write_bytes(changed)
                        os.utime(test, ns=(before.st_atime_ns, before.st_mtime_ns))
                        if mode == "stage":
                            git("-C", dest, "add", test.name)
                            test.write_bytes(contents)
                            os.utime(test, ns=(before.st_atime_ns, before.st_mtime_ns))
                    actual, _, (checked, hit) = status(
                        "proof", ("--no-optional-locks",)
                    )
                    native = cmd(
                        [
                            GIT,
                            "-C",
                            dest,
                            "--no-optional-locks",
                            "status",
                            "--porcelain",
                        ],
                        env,
                    )
                    assert actual == native, (mode, actual, native)
                    if mode != "later_edit":
                        assert os.fsencode(test.name) in actual, (mode, actual)
                    controls.append(
                        dict(
                            case=mode,
                            status=actual.decode().splitlines(),
                            native_agreed=True,
                            raw_comparisons=checked,
                            proof_hits=hit,
                        )
                    )
                if broker:
                    broker.release()
                git("worktree", "remove", "--force", dest)
        if case == "small" and a.streams:
            import fcntl

            for reason in ("cache_write_locked", "seed_cleared"):
                create("proof")
                with ExitStack() as stack:
                    if reason == "cache_write_locked":
                        busy = stack.enter_context(
                            (seed.parent.parent / "lock").open("r")
                        )
                        fcntl.flock(busy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    else:
                        cmd([a.anton, "clear-seeds"], env)
                    actual, _, (checked, hits) = status(
                        "proof", ("--no-optional-locks",)
                    )
                    assert not actual and checked == 128 and not hits
                    controls.append(
                        dict(
                            case=reason,
                            status=[],
                            raw_comparisons=checked,
                            proof_hits=hits,
                        )
                    )
                git("worktree", "remove", "--force", dest)
        return dict(
            case=case,
            files=len(rows),
            tree=tree_id.decode(),
            allow_count=certified["files"],
            certificate=certified,
            allow_bytes=certified["bytes"],
            source_bytes=sum(size for _, _, size in rows.values()),
            warm=warm_cost,
            once_per_seed_validation=validation,
            trials=records,
            controls=controls,
        )
    finally:
        if broker:
            broker.close()
        cmd([a.anton, "clear-seeds"], env)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("scratch", "fixture", "git", "lib", "anton", "capture-bin", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--blocks", type=int, default=4)
    parser.add_argument(
        "--cases", nargs="+", choices=("small", "source"), default=["small", "source"]
    )
    parser.add_argument("--streams", action="store_true")
    args = parser.parse_args()
    current = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(current[0], 512), current[1]))
    result = dict(
        status="RUNNING",
        proof="stream" if args.streams else "pinned",
        binaries={
            name: hashlib.sha256(getattr(args, name).read_bytes()).hexdigest()
            for name in ("git", "lib", "anton", "capture_bin")
        },
        runs=[],
    )
    for case in args.cases:
        with tempfile.TemporaryDirectory(dir=args.scratch) as base:
            result["runs"].append(run(args, Path(base).resolve(), case))
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    result["status"] = "COMPLETE"
    args.output.write_text(json.dumps(result, indent=2) + "\n")
