#!/usr/bin/env python3
"""Measure released Anton and native Git on an Apple Clang library consumer."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import tempfile
import time

RELEASE = "v0.3.0-alpha.5"
ARCHIVE_SHA256 = "1784f28596b4d868867e5b9fe172d30f2a9ede62172c3435ff3525ac10ad74cf"
BINARY_SHA256 = "7b4a8605d1aaba2241c89d458b9e49df0a020c7eedc7bb2ddd60f483b2ea3be9"
GIT, CLANG, AR = "/usr/bin/git", "/usr/bin/clang", "/usr/bin/ar"
MEMBERS, MEMBER_BYTES = 24, 256 << 10
MARKER = b"Anton compiler fixture private archive marker"
EDITED_MARKER = b"Z" + MARKER[1:]


def run(args, env, cwd=None):
    return subprocess.run(
        args, cwd=cwd, env=env, check=True, capture_output=True, text=True, timeout=120,
    ).stdout.strip()


def timed(args, env, cwd=None):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.perf_counter()
    run(args, env, cwd)
    wall = time.perf_counter() - started
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {
        "wall_ms": wall * 1000,
        "user_ms": (after.ru_utime - before.ru_utime) * 1000,
        "system_ms": (after.ru_stime - before.ru_stime) * 1000,
    }


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(root, env):
    repo = root / "source"
    generated = root / "library-build"
    generated.mkdir()
    run([GIT, "init", "-qb", "main", repo], env)

    rng = random.Random(1009)
    objects = []
    expected = 0
    for index in range(MEMBERS):
        payload = rng.getrandbits(MEMBER_BYTES * 8).to_bytes(MEMBER_BYTES, "little")
        if index == 0:
            payload = MARKER + payload[len(MARKER):]
        expected += sum(payload)
        literals = "\n".join(
            '"' + "".join(f"\\x{byte:02x}" for byte in payload[start:start + 64]) + '"'
            for start in range(0, len(payload), 64)
        )
        unit = generated / f"lib{index:02}.c"
        obj = unit.with_suffix(".o")
        unit.write_text(
            f"static const unsigned char payload[] =\n{literals};\n"
            f"const unsigned char *lib{index:02}(void) {{ return payload; }}\n"
        )
        run([CLANG, "-O2", "-c", unit, "-o", obj], env)
        objects.append(obj)

    archive = repo / "libfixture.a"
    run([AR, "rcs", archive, *objects], env)
    members = run([AR, "-t", archive], env).splitlines()
    assert [entry for entry in members if not entry.startswith("__.SYMDEF")] == [
        obj.name for obj in objects
    ]
    assert archive.read_bytes().count(MARKER) == 1

    consumer_units = []
    for index in range(0, MEMBERS, 2):
        first, second = f"{index:02}", f"{index + 1:02}"
        unit = f"consumer{first}.c"
        (repo / unit).write_text(
            f"extern const unsigned char *lib{first}(void), *lib{second}(void);\n"
            f"unsigned long consume{first}(void) {{\n"
            f"  const unsigned char *a = lib{first}(), *b = lib{second}();\n"
            "  unsigned long sum = 0;\n"
            f"  for (unsigned i = 0; i < {MEMBER_BYTES}; ++i) sum += a[i] + b[i];\n"
            "  return sum;\n}\n"
        )
        consumer_units.append(unit)
    declarations = "\n".join(
        f"unsigned long consume{index:02}(void);" for index in range(0, MEMBERS, 2)
    )
    total = " + ".join(f"consume{index:02}()" for index in range(0, MEMBERS, 2))
    (repo / "main.c").write_text(
        f'#include <stdio.h>\n{declarations}\n'
        f'int main(void) {{ printf("%lu\\n", {total}); return 0; }}\n'
    )
    run([GIT, "-C", repo, "add", "."], env)
    run([GIT, "-C", repo, "-c", "user.name=Fixture", "-c",
         "user.email=fixture@example.invalid", "commit", "-qm", "Compiler fixture"], env)
    run([GIT, "-C", repo, "gc"], env)
    return repo, archive, ["main.c", *consumer_units], expected


def benchmark(root, binary, pairs):
    assert os.uname().sysname == "Darwin" and os.uname().machine == "arm64"
    assert sha(binary) == BINARY_SHA256
    home, state = root / "home", root / "state"
    home.mkdir(mode=0o700)
    env = {
        "HOME": str(home), "STRATA_HOME": str(state), "LANG": "C",
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "ZERO_AR_DATE": "1",
    }
    version = run([binary, "--version"], env)
    assert version == f"strata-worktrees {RELEASE[1:]}"
    device = run(["/bin/df", "-P", root], env).splitlines()[-1].split()[0]
    assert "APFS" in run(["/usr/sbin/diskutil", "info", device], env)
    repo, archive, units, expected = prepare(root, env)
    archive_sha256 = sha(archive)
    register = timed([binary, "register", repo], env)
    warm = timed([binary, "warm"], env)
    trace = root / "dispatch-trace"
    samples = []

    def build(path, output):
        return timed([CLANG, "-O2", *units, "libfixture.a", "-o", output], env, path)

    for index in range(pairs):
        order = ("native", "anton") if index % 2 == 0 else ("anton", "native")
        worktrees = {}
        for mode in order:
            path = root / f"pair-{index + 1}-{mode}"
            worktrees[mode] = path
            checkout = [GIT, "-C", repo, "worktree", "add", "--detach", path, "HEAD"]
            checkout_env = env.copy()
            if mode == "anton":
                trace.unlink(missing_ok=True)
                checkout = [binary, "dispatch", *checkout]
                checkout_env["STRATA_TRACE"] = str(trace)
            checkout_timing = timed(checkout, checkout_env)
            event = trace.read_text().strip() if mode == "anton" else None
            if mode == "anton":
                assert event == "seed-hit", event

            output = root / "consumer-output"
            output.unlink(missing_ok=True)
            first = build(path, output)
            assert run([output], env) == str(expected)
            output.unlink()
            warm_build = build(path, output)
            assert run([output], env) == str(expected)
            assert sha(path / archive.name) == archive_sha256
            assert run([GIT, "-C", path, "status", "--porcelain"], env) == ""
            samples.append({
                "pair": index + 1, "mode": mode, "position": order.index(mode) + 1,
                "dispatch_trace": event, "checkout": checkout_timing, "first_build": first,
                "warm_build": warm_build, "first_and_warm_outputs_verified": True,
            })

        edited = worktrees["anton"] / archive.name
        native = worktrees["native"] / archive.name
        before = edited.stat()
        assert before.st_nlink == 1 and before.st_ino not in {
            archive.stat().st_ino, native.stat().st_ino,
        }
        with edited.open("r+b") as stream:
            offset = stream.read().index(MARKER)
            stream.seek(offset)
            stream.write(EDITED_MARKER)
        assert edited.stat().st_ino == before.st_ino
        assert sha(edited) != archive_sha256
        assert sha(archive) == sha(native) == archive_sha256
        assert run([GIT, "-C", edited.parent, "status", "--porcelain"], env) == "M libfixture.a"
        output.unlink()
        build(edited.parent, output)
        assert run([output], env) == str(expected + EDITED_MARKER[0] - MARKER[0])
        for mode, path in worktrees.items():
            args = ["--force"] if mode == "anton" else []
            run([GIT, "-C", repo, "worktree", "remove", *args, path], env)

    return {
        "run_utc": datetime.now(timezone.utc).isoformat(),
        "filesystem": "APFS", "architecture": "arm64",
        "macos": run(["/usr/bin/sw_vers", "-productVersion"], env),
        "git": run([GIT, "--version"], env),
        "compiler": run([CLANG, "--version"], env).splitlines()[0],
        "release": RELEASE, "release_archive_sha256": ARCHIVE_SHA256,
        "release_binary_sha256": BINARY_SHA256, "anton_version": version,
        "fixture": {
            "archive_bytes": archive.stat().st_size, "archive_sha256": archive_sha256,
            "archive_members": MEMBERS, "consumer_translation_units": len(units),
            "expected_checksum": expected,
            "expected_checksum_after_edit": expected + EDITED_MARKER[0] - MARKER[0],
        },
        "registration": register, "seed_warm": warm,
        "private_archive_edits_verified": pairs,
        "samples": samples,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--parent", type=Path)
    args = parser.parse_args()
    if args.pairs < 2 or args.pairs % 2:
        parser.error("--pairs must be an even integer of at least two")
    with tempfile.TemporaryDirectory(prefix="anton-compiler-", dir=args.parent) as directory:
        result = benchmark(Path(directory).resolve(), args.binary.resolve(), args.pairs)
    print(json.dumps(result, indent=2))
