"""Validate an executable result and optionally edit its actual input in the T3 terminal."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def record(path):
    info = path.stat()
    return dict(bytes=info.st_size, sha256=digest(path), mode=stat.S_IMODE(info.st_mode),
                mtime_ns=info.st_mtime_ns, uid=info.st_uid, gid=info.st_gid)


def terminal_record(attrs):
    return attrs | {"mtime_ns": str(attrs["mtime_ns"])}


def main(config, before, after):
    settings = json.loads(Path(config).read_text())
    assert Path.cwd() == Path(settings["tree"])
    exe, stdout, stderr = (Path(settings[key]) for key in ("exe", "stdout", "stderr"))
    assert stdout.read_bytes() == b"98\n" and not stderr.read_bytes()
    result = dict(executable_sha256=digest(exe), stdout=stdout.read_text(),
                  compiler_shell_ms=(int(after)-int(before))/1e6)
    library = Path(settings["library"])
    assert record(library) == settings["original"]
    result["observed_artifact"] = terminal_record(settings["original"])
    if change := settings.get("edit"):
        start = time.monotonic_ns()
        with library.open("r+b") as file:
            header = file.read(68)
            assert header[:8] == b"!<arch>\n" and header[66:68] == b"`\n"
            assert header[16:28].strip().isdigit()
            file.seek(16)
            assert file.write(change["timestamp"].encode().ljust(12)) == 12
            file.flush()
            os.fsync(file.fileno())
        library.chmod(change["new"]["mode"])
        stamp = change["new"]["mtime_ns"]
        os.utime(library, ns=(stamp, stamp))
        assert record(library) == change["new"]
        result.update(edit_ms=(time.monotonic_ns()-start)/1e6,
                      written_artifact=terminal_record(change["new"]))
    print("\n__ANTON_BUILD__" + json.dumps(result) + "\n", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
