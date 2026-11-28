#!/usr/bin/env python3
"""User-level Git worktree cache and background maintenance."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

HOME = Path.home()
STATE = Path(
    os.environ.get("STRATA_HOME", HOME / ".local/share/strata-worktrees")
).absolute()
REGISTRY = STATE / "repositories.json"
HERE = Path(__file__).resolve().parent


def output(git, cwd, *args):
    return subprocess.check_output([git, "-C", cwd, *args], stderr=subprocess.DEVNULL)


def common_dir(git, repo):
    return Path(
        os.fsdecode(
            output(
                git, repo, "rev-parse", "--path-format=absolute", "--git-common-dir"
            ).rstrip(b"\n")
        )
    ).resolve(strict=True)


def watched():
    path = STATE / "trusted-roots.json"
    return json.loads(path.read_text()) if path.is_file() else []


def can_enroll(cwd):
    return any(Path(root) == cwd or Path(root) in cwd.parents for root in watched())


def registry():
    return json.loads(REGISTRY.read_text()) if REGISTRY.exists() else {}


def write_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def private_state():
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = STATE.lstat()
    if STATE.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError("state directory must be private to the current user")


@contextlib.contextmanager
def lock(name, blocking=True):
    with (STATE / name).open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def native_git():
    # The shim checks this environment variable for internal Git commands.
    installed = STATE / "bin/git"
    for directory in os.get_exec_path():
        executable = Path(directory or ".") / "git"
        if executable.is_file() and os.access(executable, os.X_OK):
            if installed.is_file() and executable.samefile(installed):
                continue
            return str(executable.absolute())
    raise RuntimeError("native Git executable missing from PATH")


def cache_for(common):
    return STATE / "seeds" / hashlib.sha256(os.fsencode(common)).hexdigest()


def register(git, repo, remove=False, *, automatic=False):
    common = common_dir(git, repo)
    top = Path(
        os.fsdecode(output(git, repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))
    ).resolve()
    if common.stat().st_uid != os.getuid() or top.stat().st_uid != os.getuid():
        raise ValueError("only owned repositories may be enrolled")
    if not remove:
        rows = output(git, repo, "worktree", "list", "--porcelain", "-z").split(b"\0")
        if rows and rows[0].startswith(b"worktree "):
            main = Path(os.fsdecode(rows[0][9:]))
            if (
                main.is_dir()
                and (main / ".git").exists()
                and common_dir(git, main) == common
            ):
                top = main.resolve()
    with lock("registry.lock"):
        entries = registry()
        if automatic and (str(common) in entries or not can_enroll(common)):
            return common
        if remove:
            entries[str(common)] = None
        else:
            entries[str(common)] = str(top)
        write_json(REGISTRY, entries)
    return common


def request_git(default, requested):
    # T3's macOS login shell and a user's interactive shell can select different
    # Git versions. Only run the service-selected Git or a standard installation.
    allowed = [default, "/usr/bin/git"]
    if sys.platform == "darwin":
        allowed.extend(("/opt/homebrew/bin/git", "/usr/local/bin/git"))
    for candidate in allowed:
        if (
            Path(candidate).is_file()
            and Path(requested).is_file()
            and os.path.samefile(candidate, requested)
        ):
            return candidate
    return None


def run_background(git, *, warm_only=False):
    import seed

    failures = 0
    with lock("maintenance.lock", False):
        if sys.platform == "linux" and not warm_only and watched():
            from discovery import discover

            cursor = STATE / "discovery.json"
            state = json.loads(cursor.read_text()) if cursor.exists() else {}
            for candidate in discover(git, watched(), registry(), state=state):
                try:
                    register(git, candidate, automatic=True)
                except (OSError, ValueError, subprocess.CalledProcessError):
                    continue
            write_json(cursor, state)
        for common, repo in registry().items():
            if repo is None:
                continue
            try:
                if str(common_dir(git, repo)) != common:
                    continue
                cache = cache_for(common)
                cache.mkdir(mode=0o700, parents=True, exist_ok=True)
                result = {}
                if warm_only or sys.platform == "darwin":
                    result["warm"] = bool(seed.warm(repo, cache, git=git))
                with tempfile.TemporaryDirectory(dir=cache) as t:
                    request = Path(t) / "request"
                    try:
                        os.replace(cache / "requested.json", request)
                    except FileNotFoundError:
                        pass
                    else:
                        entry = json.loads(request.read_text())
                        ref = entry["ref"] if isinstance(entry, dict) else entry
                        selected = (
                            request_git(git, entry["git"])
                            if isinstance(entry, dict)
                            else git
                        )
                        if selected and (
                            ref != "HEAD" or "warm" not in result or selected != git
                        ):
                            result["requested_warm"] = bool(
                                seed.warm(repo, cache, ref, git=selected)
                            )
                if sys.platform == "linux" and not warm_only:
                    from linux_worker import scan

                    result["background"] = scan(
                        repo,
                        max_files=2048,
                        max_bytes=128 << 20,
                        state_dir=cache / "dedup",
                        max_indexes=2,
                    )
                print(json.dumps(result), flush=True)
            except Exception as exc:
                failures += 1
                print(
                    f"strata maintenance: {type(exc).__name__}: {exc}", file=sys.stderr
                )
    return bool(failures)


def clear_seeds():
    """Drop only this installation's private, regenerable checkout seeds."""
    import seed

    removed = 0
    with lock("maintenance.lock"):
        for cache in (STATE / "seeds").glob("*/*"):
            if (
                not re.fullmatch("[0-9a-f]{64}", cache.name)
                or cache.name != cache.parent.name
            ):
                continue
            seed._assert_private(cache.parent)
            seed._assert_private(cache)
            with seed._lock(cache):
                for bundle in cache.iterdir():
                    if not re.fullmatch("[0-9a-f]{64}", bundle.name):
                        continue
                    seed._assert_private(bundle)
                    seed._discard(bundle / "tree")
                    shutil.rmtree(bundle)
                    removed += 1
    return removed


def dispatch(git, args):
    def stock():
        os.execv(git, [git, *args])

    if not REGISTRY.is_file() and not (STATE / "trusted-roots.json").is_file():
        stock()
    # The fast-path summary is in English. Let Git handle translated output.
    messages_locale = (
        os.environ.get("LC_ALL")
        or os.environ.get("LC_MESSAGES")
        or os.environ.get("LANG")
        or "C"
    )
    if messages_locale not in ("C", "POSIX"):
        languages = [messages_locale, *os.environ.get("LANGUAGE", "").split(":")]
        for language in languages:
            base = language.split("@", 1)[0].split(".", 1)[0].split("_", 1)[0].lower()
            if base not in ("", "c", "posix", "en"):
                stock()
    # Let Git handle alternate repository/index/worktree environments.
    if any(
        k in os.environ
        for k in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY",
            "GIT_NAMESPACE",
            "GIT_CONFIG_PARAMETERS",
            "GIT_LITERAL_PATHSPECS",
            "GIT_CEILING_DIRECTORIES",
        )
    ):
        stock()
    cwd = Path.cwd()
    pos = 0
    hook_git_options = []
    while pos + 1 < len(args) and args[pos] in ("-C", "-c"):
        opt, value = args[pos : pos + 2]
        pos += 2
        if opt == "-C":
            if value:
                cwd = cwd / value
                if not cwd.is_dir() or not os.access(cwd, os.X_OK):
                    stock()
        elif value != "checkout.workers=0":
            stock()
        else:
            hook_git_options.extend((opt, value))
    if args[pos : pos + 2] != ["worktree", "add"]:
        stock()
    rest = args[pos + 2 :]
    det = False
    new = None
    locked = False
    reason = None
    if rest[:1] == ["--lock"]:
        locked = True
        rest = rest[1:]
        if rest[:1] == ["--reason"] and len(rest) >= 2:
            reason = rest[1]
            rest = rest[2:]
    if rest[:1] == ["--detach"]:
        det = True
        rest = rest[1:]
    elif rest[:1] == ["-b"] and len(rest) >= 2:
        new = rest[1]
        rest = rest[2:]
    if rest[:1] == ["--"]:
        rest = rest[1:]
    if len(rest) != 2 or any(not x or x.startswith("-") for x in rest):
        stock()
    # Subprocesses called by the provider must go directly to Git. The
    # stock path preserves the caller's environment, also for checkout hooks.
    try:
        common = common_dir(git, cwd)
        entries = registry()
        if str(common) in entries and entries[str(common)] is None:
            stock()
        if str(common) not in entries:
            if not can_enroll(cwd.resolve()):
                stock()
            # Enroll the repo only when its actual common directory is trusted.
            if not can_enroll(common):
                stock()
            register(git, cwd, automatic=True)
            if not registry().get(str(common)):
                stock()
    except (OSError, ValueError, subprocess.CalledProcessError):
        stock()
    import seed

    status = 0
    try:
        published = seed.try_add(
            cwd,
            cwd / rest[0],
            rest[1],
            cache_for(common),
            git=git,
            create_branch=new,
            detach=det,
            quiet=False,
            locked=locked,
            reason=reason,
            hook_git_options=hook_git_options,
        )
    except seed.PostCheckoutExit as error:
        published = True
        status = error.status
    if published:
        trace = os.environ.get("STRATA_TRACE")
        if trace:
            try:
                with open(trace, "a") as f:
                    f.write("seed-hit\n")
            except OSError:
                pass
        return status
    # Keep one latest missed revision per enrolled repository. Git still
    # performs the actual checkout now; the timer can prepare a future hit.
    try:
        if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*", rest[1]):
            cache = cache_for(common)
            cache.mkdir(parents=True, mode=0o700, exist_ok=True)
            write_json(cache / "requested.json", {"ref": rest[1], "git": git})
    except OSError:
        pass
    stock()


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "dispatch":
        return dispatch(sys.argv[2], sys.argv[3:])
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ("register", "unregister"):
        subs.add_parser(name).add_argument("repository", type=Path)
    for name in ("watch", "unwatch"):
        subs.add_parser(name).add_argument("directory", type=Path)
    for name in (
        "maintain",
        "warm",
        "clear-seeds",
        "status",
        "install",
        "uninstall",
        "enable-shell",
        "disable-shell",
    ):
        subs.add_parser(name)
    a = parser.parse_args()
    private_state()
    git = native_git()
    if a.command in ("register", "unregister"):
        print(register(git, a.repository, a.command == "unregister"))
    elif a.command in ("watch", "unwatch"):
        root = a.directory.resolve(strict=True)
        if not root.is_dir() or root.stat().st_uid != os.getuid():
            raise ValueError("expected an owned directory")
        with lock("registry.lock"):
            roots = set(watched())
            if a.command == "watch":
                roots.add(str(root))
            else:
                roots.discard(str(root))
            write_json(STATE / "trusted-roots.json", sorted(roots))
    elif a.command in ("maintain", "warm"):
        os.environ["STRATA_BYPASS"] = "1"
        try:
            return run_background(git, warm_only=a.command == "warm")
        except BlockingIOError:
            return 0
    elif a.command == "clear-seeds":
        print(f"Removed {clear_seeds()} cached seeds.")
    elif a.command == "status":
        entries = registry()
        print(
            json.dumps(
                {
                    "state": str(STATE),
                    "registered": {k: v for k, v in entries.items() if v is not None},
                    "excluded": [k for k, v in entries.items() if v is None],
                    "trusted_roots": watched(),
                    "shim_directory": str(STATE / "bin"),
                },
                indent=2,
            )
        )
    else:
        from installation import manage

        manage(a.command, STATE, HERE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
