"""Qualify stream receipts across independently formatted, removable APFS volumes."""

from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from stream_attr import stream_facts
from volume_attr import volume

lib = ctypes.CDLL(None, use_errno=True)
name = b"tracked"
correct = hashlib.shake_256(b"source").digest(131072)
changed = hashlib.shake_256(b"unrelated").digest(len(correct))


def oid(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).digest()


def command(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


@contextmanager
def mount(image, path):
    path.mkdir(exist_ok=True)
    command(
        "hdiutil", "attach", "-nobrowse", "-owners", "on", "-mountpoint", path, image
    )
    try:
        yield path
    finally:
        for attempt in range(8):
            try:
                command("hdiutil", "detach", path)
                break
            except subprocess.CalledProcessError:
                if attempt == 7:
                    raise
                time.sleep(0.5)


def compare(libpath, cert, dest):
    out = subprocess.check_output(
        [sys.executable, __file__, "check", libpath, cert, dest]
    )
    return json.loads(out)


def readout(libpath, cert, dest):
    os.environ["ANTON_PROBE_CERT"] = os.fspath(cert)
    with dest.open("rb", buffering=0) as fd:
        f = fd.fileno()
        fact = stream_facts(f)
        checker = ctypes.CDLL(str(libpath)).anton_probe_verify
        checker.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        n = checker(f, name, oid(correct), 0)
        return dict(
            accept=bool(n),
            bytes_match=oid(fd.read()) == oid(correct),
            dev=os.fstat(f).st_dev,
            stream=fact[-1] if fact else None,
            generation=fact[1] if fact else None,
        )


def populate(root, data):
    store = root / "store"
    (store / "bundle/tree").mkdir(parents=True)
    (store / "lock").touch()
    src = store / "bundle/tree/tracked"
    src.write_bytes(data)
    os.chflags(src, stat.UF_IMMUTABLE)
    dest = root / "checkout"
    if lib.clonefile(os.fsencode(src), os.fsencode(dest), 0):
        raise OSError(ctypes.get_errno(), "clonefile")
    os.chflags(dest, 0)
    return src.parent, dest


def run(base, old_lib, new_lib):
    import importlib.util

    previous = Path(__file__).resolve().parents[1] / "original-stream" / "certify.py"
    spec = importlib.util.spec_from_file_location("previous_receipt", previous)
    previous_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(previous_module)
    old_cert = previous_module.certify
    from certify import certify

    rows = {name: (b"100644", oid(correct), len(correct))}
    a, b = (base / (n + ".sparseimage") for n in ("first", "second"))
    for image in (a, b):
        command(
            "hdiutil",
            "create",
            "-quiet",
            "-size",
            "128m",
            "-fs",
            "APFS",
            "-type",
            "SPARSE",
            image,
        )
    old = base / "a"
    new = base / "b"
    trials = {}

    def both(label, certdir, dest):
        trials[label] = {
            kind: compare(dll, certdir / filename, dest)
            for kind, dll, filename in (
                ("original", old_lib, "v1"),
                ("volume_bound", new_lib, "v2"),
            )
        }

    with mount(a, old):
        seed, dest = populate(old, correct)
        for fn, label in ((old_cert, "v1"), (certify, "v2")):
            cert, _ = fn(seed, rows)
            cert.rename(cert.parent / label)
        both("first_mount", seed.parent, dest)
        with (seed.parent / "v2").open("rb") as f:
            first_uuid = volume(f.fileno())
    with mount(b, new):
        other, different = populate(new, changed)
        with mount(a, old):
            certdir = old / "store/bundle"
            with (other / "tracked").open("rb") as f:
                assert volume(f.fileno()) != first_uuid
            both("source_reattached", certdir, old / "checkout")
            both("other_volume", certdir, different)
            for n in ("v1", "v2"):
                shutil.copyfile(certdir / n, other.parent / n)
            both("copied_receipt_on_other_volume", other.parent, different)
            src = certdir / "v2"
            damaged = certdir / "damaged"
            data = bytearray(src.read_bytes())
            data[-1] ^= 1
            damaged.write_bytes(data)
            trials["damaged_receipt"] = compare(new_lib, damaged, old / "checkout")
            assert not trials["damaged_receipt"]["accept"]
    for label in ("first_mount", "source_reattached"):
        assert (
            trials[label]["volume_bound"]["accept"]
            and trials[label]["volume_bound"]["bytes_match"]
        )
    for label in ("other_volume", "copied_receipt_on_other_volume"):
        assert (
            not trials[label]["volume_bound"]["accept"]
            and not trials[label]["volume_bound"]["bytes_match"]
        )
    return trials


if __name__ == "__main__":
    if sys.argv[1] == "check":
        print(json.dumps(readout(*map(Path, sys.argv[2:]))))
    else:
        base = Path(tempfile.mkdtemp(dir=sys.argv[1])).resolve()
        try:
            print(json.dumps(run(base, *map(Path, sys.argv[2:])), indent=2))
        finally:
            if not any(os.path.ismount(base / n) for n in ("a", "b")):
                shutil.rmtree(base)
