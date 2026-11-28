"""Bounded discovery of Git linked worktrees on explicitly watched Btrfs roots."""

from contextlib import ExitStack, contextmanager
import ctypes
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import time

from linux_worker import mount_id, mount_type, open_path


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_DIRENT = struct.Struct("=QqHB")
_DIR_TYPES = (0, 4)  # DT_UNKNOWN, DT_DIR
_SKIP_DIRS = {"node_modules", "vendor", "target", "dist", "build", "__pycache__"}
_METADATA_MAX = 4096
_RESCAN_SECONDS = 30
_LIBC = ctypes.CDLL(None, use_errno=True)
_GETDENTS = getattr(_LIBC, "getdents64", None)
if _GETDENTS is not None:
    _GETDENTS.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t)
    _GETDENTS.restype = ctypes.c_ssize_t


def _owned(info):
    return info.st_uid == os.getuid() and not info.st_mode & 0o022


@contextmanager
def _watch_root(path):
    # Open each absolute component without following symbolic links.
    fd = os.open("/", _DIR_FLAGS)
    try:
        for component in path.parts[1:]:
            child = os.open(component, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        if not _owned(os.fstat(fd)) or mount_type(mount_id(fd)) != b"btrfs":
            raise PermissionError(path)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _directory(anchor, relative):
    # open_path pins within the current Btrfs mount and rejects symlinks.
    fd = os.open(".", _DIR_FLAGS, dir_fd=anchor)
    try:
        for component in relative.parts:
            pinned = open_path(fd, os.fsencode(component))
            try:
                child = os.open(".", _DIR_FLAGS, dir_fd=pinned)
            finally:
                os.close(pinned)
            os.close(fd)
            fd = child
            if not _owned(os.fstat(fd)):
                raise PermissionError(relative)
        yield fd
    finally:
        os.close(fd)


def _metadata(fd, name):
    pinned = open_path(fd, name)
    try:
        info = os.fstat(pinned)
        if (not stat.S_ISREG(info.st_mode) or not _owned(info)
                or info.st_nlink != 1 or not 0 < info.st_size <= _METADATA_MAX):
            return None
        with open(f"/proc/self/fd/{pinned}", "rb") as handle:
            data = handle.read(_METADATA_MAX + 1)
        if len(data) <= _METADATA_MAX and b"\0" not in data:
            return data.removesuffix(b"\n")
    finally:
        os.close(pinned)
    return None


def _pointer(parent, data):
    if not data or b"\n" in data or b"\r" in data:
        return None
    pointer = Path(os.fsdecode(data))
    # Git emits relative links with leading parents. Do not normalize through
    # a named component that the kernel could resolve as a symbolic link.
    parts = list(pointer.parts)
    while parts and parts[0] == "..":
        parts.pop(0)
    if ".." in parts or pointer.anchor == "//":
        return None
    return Path(os.path.normpath(parent / pointer))


def _verified_common(git, path, fd, roots, known, deadline):
    marker = _metadata(fd, b".git")
    if marker is None or not marker.startswith(b"gitdir: "):
        return None
    admin = _pointer(path, marker[8:])
    if admin is None or admin.parent.name != "worktrees":
        return None
    common = admin.parent.parent
    if common in known:
        return None
    trusted = next((root for root in roots if common.is_relative_to(root)), None)
    if trusted is None:
        return None
    with _watch_root(trusted) as anchor, _directory(anchor, admin.relative_to(trusted)) as admin_fd:
        if (_pointer(admin, _metadata(admin_fd, b"gitdir")) != path / ".git"
                or _pointer(admin, _metadata(admin_fd, b"commondir")) != common):
            return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    result = subprocess.run(
        [git, "rev-parse", "--path-format=absolute", "--show-toplevel",
         "--git-dir", "--git-common-dir"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
        env=env, cwd=f"/proc/self/fd/{fd}", pass_fds=(fd,), timeout=min(remaining, 0.25),
    )
    expected = b"".join(os.fsencode(item) + b"\n" for item in (path, admin, common))
    if result.returncode == 0 and result.stdout == expected:
        return common
    return None


def _next_child(fd, cookie, budget):
    """Read one bounded page. Keep the filesystem's cookie for the last entry."""
    os.lseek(fd, cookie, os.SEEK_SET)
    page = ctypes.create_string_buffer(4096)
    length = _GETDENTS(fd, page, len(page))
    if length == -1:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    if not length:
        return None, cookie, 1, True
    raw = page.raw
    offset = used = 0
    while offset < length and used < budget:
        _, cookie, size, kind = _DIRENT.unpack_from(raw, offset)
        name = os.fsdecode(raw[offset + _DIRENT.size:offset + size].split(b"\0", 1)[0])
        offset += size
        used += 1
        if kind in _DIR_TYPES and not name.startswith(".") and name not in _SKIP_DIRS:
            return name, cookie, used, False
    return None, cookie, used, False


def discover(git, roots, registered_paths, *, state, max_entries=128,
             max_candidates=8, max_depth=2, max_seconds=0.5):
    """Return one linked worktree per unregistered common directory.

    Keep the JSON-serializable state between daemon invocations. Budgets limit
    directory checks, entries and Git invocations per call. Watch roots can
    overlap or be separate, but each returned worktree and common directory
    must be inside an explicitly watched root on local Btrfs.
    """
    if not 0 <= max_depth <= 3 or min(max_entries, max_candidates, max_seconds) <= 0:
        raise ValueError("invalid discovery budget")
    if (not sys.platform.startswith("linux") or _GETDENTS is None
            or os.uname().machine not in {"x86_64", "aarch64"}):
        return []
    roots = sorted({
        path for root in roots if (path := Path(root)).is_absolute()
        and ".." not in path.parts and path.anchor == "/" and path != Path("/")
    }, key=lambda path: (-len(path.parts), path))
    if not roots:
        state.clear()
        return []
    if state.get("depth") != max_depth:
        state.clear()
        state["depth"] = max_depth
    known = {Path(path) for path in registered_paths}
    scans = state.get("scans", {})
    scans = {str(root): scans.get(str(root), {}) for root in roots}
    state["scans"] = scans
    next_root = state.get("next", 0) % len(roots)
    deadline = time.monotonic() + max_seconds
    found = []
    probes = work = 0
    inactive = set()
    with ExitStack() as opened:
        anchors = {}
        while (work < max_entries and probes < max_candidates
               and len(inactive) < len(roots) and time.monotonic() < deadline):
            root = roots[next_root]
            next_root = (next_root + 1) % len(roots)
            if root in inactive:
                continue
            scan = scans[str(root)]
            if scan.get("rescan_at", 0) > time.time():
                inactive.add(root)
                continue
            stack = scan.setdefault("stack", [{"path": "."}])
            frame = stack[-1]
            relative = Path(frame["path"])
            try:
                if root not in anchors:
                    anchors[root] = opened.enter_context(_watch_root(root))
                with _directory(anchors[root], relative) as fd:
                    info = os.fstat(fd)
                    stamp = [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
                    if stamp != frame.get("stamp"):
                        frame.clear()
                        frame.update(path=str(relative), stamp=stamp)
                    if "cookie" not in frame:
                        work += 1
                        frame["cookie"] = 0
                        try:
                            marker = os.stat(".git", dir_fd=fd, follow_symlinks=False)
                        except FileNotFoundError:
                            if len(relative.parts) >= max_depth:
                                stack.pop()
                        else:
                            stack.pop()
                            if stat.S_ISREG(marker.st_mode):
                                probes += 1
                                path = root / relative
                                common = _verified_common(git, path, fd, roots, known, deadline)
                                if common is not None:
                                    known.add(common)
                                    found.append(path)
                    else:
                        child, cookie, used, done = _next_child(
                            fd, frame["cookie"], max_entries - work
                        )
                        work += used
                        frame["cookie"] = cookie
                        if child is not None:
                            stack.append({"path": str(relative / child)})
                        elif done:
                            stack.pop()
            except (OSError, subprocess.SubprocessError):
                # Do not retry a vanished, inaccessible or invalid entry until
                # the next pass. Marker processing may already have popped it.
                work += 1
                if stack and stack[-1] is frame:
                    stack.pop()
            if not stack:
                scan.clear()
                scan["rescan_at"] = time.time() + _RESCAN_SECONDS
                inactive.add(root)
    state["next"] = next_root
    return found
