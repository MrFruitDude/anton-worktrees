"""Provision eligible Git checkouts from private, commit-addressed native clones.

The adapter must check repository registration before calling either entry point.
A fast-path miss leaves Git free to run the original command.
"""

import ctypes
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile

DARWIN = sys.platform == "darwin"
LINUX = sys.platform == "linux"
LIBC = ctypes.CDLL(None, use_errno=True)
HEX = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SIMPLE_REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*\Z")
IMMUTABLE = 2  # Darwin UF_IMMUTABLE
BTRFS_READ_ONLY = 2  # BTRFS_SUBVOL_RDONLY
SEED_VERSION = b"strata-worktree-seed-v2"
CACHE_LIMIT = 4
ENV_ALLOWED = {"GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT", "GIT_PAGER",
               "GIT_PROGRESS_DELAY", "GIT_CONFIG_COUNT", "GIT_CONFIG_NOSYSTEM",
               "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
               "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE",
               "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE"}
CONFIG_BLOCK = {
    b"core.hookspath", b"core.sparsecheckout", b"core.sparsecheckoutcone",
    b"core.splitindex", b"core.fsmonitor", b"core.worktree",
    b"extensions.refstorage",
    b"index.sparse", b"worktree.userelativepaths", b"submodule.recurse",
}
CONFIG_PREFIXES = (b"core.", b"extensions.", b"index.", b"checkout.", b"worktree.", b"filter.")
PERFORMANCE_CONFIG = (b"checkout.workers", b"checkout.thresholdforparallelism")
ACTIVE_HOOKS = {"post-checkout", "post-index-change", "reference-transaction"}


class SeedError(RuntimeError):
    """Registration may have changed. Stop instead of replaying the Git command."""


class Ineligible(Exception):
    """The original Git command must handle this input."""


@dataclass(frozen=True)
class Checkout:
    common: Path
    commit: str
    tree: str
    mode: int
    key: str
    filters: bool


def _git(git, repo, *args, env=None, check=True):
    return subprocess.run([git, "-C", os.fspath(repo), *map(os.fspath, args)],
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=check)


def _private_git(git, repo, *args, env=None, check=True):
    # A configured checkout hook is routed to ordinary Git. Keep hooks
    # suppressed in a private scratch location even with live config changes.
    hook_opts = [option for name in ACTIVE_HOOKS for option in ("-c", f"hook.{name}.enabled=false")]
    return _git(git, repo, "-c", "core.hooksPath=/dev/null", *hook_opts,
                *args, env=env, check=check)


def _path(raw):
    path = Path(os.fsdecode(raw))
    if not path.is_absolute():
        raise Ineligible("nonabsolute Git path")
    return path


def _missing(path):
    return not os.path.lexists(path)


def _supported_environment():
    env = os.environ
    count = env.get("GIT_CONFIG_COUNT", "0")
    if not re.fullmatch(r"[0-9]", count):
        return False
    overrides = set()
    accepted = {"safe.barerepository": "explicit", "maintenance.auto": "false", "gc.auto": "0"}
    for number in range(int(count)):
        key, value = "GIT_CONFIG_KEY_" + str(number), "GIT_CONFIG_VALUE_" + str(number)
        expected = accepted.get(env.get(key, "").lower())
        if expected is None or env.get(value) != expected:
            return False
        overrides.update((key, value))
    return all(not key.startswith("GIT_") or key in ENV_ALLOWED or key in overrides
               for key in env)


def _inspect(git, repo, ref, mode):
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1")
    if (not (DARWIN or LINUX) or not SIMPLE_REF.fullmatch(ref)
            or not _supported_environment()):
        raise Ineligible("platform, ref or environment")
    result = _git(git, repo, "rev-parse", "--path-format=absolute",
                  "--git-common-dir", "--git-path", "hooks", "--git-path", "info/attributes",
                  ref + "^{commit}", ref + "^{tree}", env=env)
    lines = result.stdout.splitlines()
    if len(lines) != 5 or result.stderr or not all(HEX.fullmatch(s) for s in lines[3:]):
        raise Ineligible("ambiguous or unsupported Git path or ref")
    common, hooks, local_attrs = map(_path, lines[:3])
    common = common.resolve(strict=True)
    common_info = common.stat()
    if common_info.st_uid != os.getuid():
        raise Ineligible("unowned repository")
    if any(os.access(hooks / name, os.X_OK) and os.path.isfile(hooks / name)
           for name in ACTIVE_HOOKS):
        raise Ineligible("checkout, index or ref hook")
    if any(not _missing(common / rel) for rel in ("refs/replace", "info/grafts")):
        raise Ineligible("Git object replacements or grafts")
    packed = common / "packed-refs"
    if not _missing(packed) and b" refs/replace/" in packed.read_bytes():
        raise Ineligible("packed Git object replacements")

    # Respect included/global/repo config. Only checkout-dependent entries are
    # fingerprinted so ordinary branch and alias updates do not invalidate seeds.
    config = _git(git, repo, "config", "--null", "--list", env=env).stdout
    attrs = _git(git, repo, "var", "-l", env=env).stdout.splitlines()
    known_attrs = {line.partition(b"=")[0]: line.partition(b"=")[2]
                   for line in attrs if line.startswith((b"GIT_ATTR_SYSTEM=", b"GIT_ATTR_GLOBAL="))}
    if len(known_attrs) != 2 or any(not value for value in known_attrs.values()):
        raise Ineligible("unknown system/global attributes")
    if any(not _missing(path) for path in [local_attrs, *map(_path, known_attrs.values())]):
        raise Ineligible("external checkout attributes")

    binary = Path(shutil.which(git) or git).resolve(strict=True)
    binary_stat = binary.stat()
    identity = hashlib.sha256(SEED_VERSION)
    for item in (
        os.fsencode(common), str(common_info.st_dev).encode(), str(common_info.st_ino).encode(),
        lines[4], oct(mode).encode(), os.fsencode(binary), str(binary_stat.st_mtime_ns).encode(),
    ):
        identity.update(b"\0" + item)
    filters = False
    for record in config.split(b"\0"):
        key, _, value = record.partition(b"\n")
        if (key.startswith((b"hook.", b"includeif.")) or key == b"core.attributesfile"
                or key == b"core.checkstat" and value.lower() != b"default"
                or key == b"core.trustctime" and value.lower() not in (b"true", b"yes", b"on", b"1")
                or key in CONFIG_BLOCK and value.lower() not in (b"false", b"no", b"off", b"0")):
            raise Ineligible("checkout configuration")
        if key == b"extensions.worktreeconfig" and value.lower() not in (b"false", b"no", b"off", b"0"):
            # The extension can be enabled before any per-worktree config is
            # created. A populated config is specific to a checkout location.
            admin_path = _git(git, repo, "rev-parse", "--path-format=absolute",
                              "--git-path", "config.worktree", env=env)
            if (admin_path.stderr or not _missing(common / "config.worktree")
                    or not _missing(_path(admin_path.stdout.rstrip(b"\n")))):
                raise Ineligible("per-worktree checkout configuration")
        filters |= key.startswith(b"filter.")
        if key.startswith(CONFIG_PREFIXES) and key not in PERFORMANCE_CONFIG:
            identity.update(b"\0" + record)
    return Checkout(common, lines[3].decode(), lines[4].decode(), mode, identity.hexdigest(), filters)


def _assert_private(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise Ineligible("seed storage must be owner-only")
    return info


def _inherits_acl(path):
    if LINUX:
        return any(key.startswith("system.posix_acl") for key in os.listxattr(path))
    if DARWIN:
        # Darwin reports ENOENT for an existing directory with no extended ACL.
        # Reject other errors as well as ACLs, including limited inheritance.
        LIBC.acl_get_file.argtypes = [ctypes.c_char_p, ctypes.c_int]
        LIBC.acl_get_file.restype = ctypes.c_void_p
        LIBC.acl_free.argtypes = [ctypes.c_void_p]
        ctypes.set_errno(0)
        acl = LIBC.acl_get_file(os.fsencode(path), 0x100)
        if acl:
            LIBC.acl_free(acl)
            return True
        return ctypes.get_errno() != errno.ENOENT
    return True


def _mount_mode(path):
    """Determine mkdir mode without changing the process-wide umask."""
    with tempfile.TemporaryDirectory(dir=path, prefix=".strata-mode-") as name:
        child = Path(name) / "mode"
        child.mkdir()
        return stat.S_IMODE(child.stat().st_mode)


def _cache_path(cache_dir, common, create=False):
    cache = Path(cache_dir)
    if create:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    _assert_private(cache)
    directory = cache / hashlib.sha256(os.fsencode(common)).hexdigest()
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    _assert_private(directory)
    return directory


def _os_result(result):
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _rename_new(src, dst):
    if DARWIN:
        _os_result(LIBC.renamex_np(os.fsencode(src), os.fsencode(dst), 4))
    else:
        _os_result(LIBC.renameat2(-100, os.fsencode(src), -100, os.fsencode(dst), 1))


def _create_subvolume(dst, src=None, delete=False):
    # struct btrfs_ioctl_vol_args uses an fd followed by a terminated path.
    parent = os.open(dst.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    source = -1
    try:
        if src is not None:
            source = os.open(src, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        operation = 15 if delete else (1 if src is not None else 14)
        args = bytearray(struct.pack("=q4088s", source, os.fsencode(dst.name)))
        fcntl.ioctl(parent, 0x50009400 | operation, args, True)
    finally:
        if source >= 0:
            os.close(source)
        os.close(parent)


def _btrfs_flags(path, readonly=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        result = fcntl.ioctl(fd, 0x80089419, bytes(8))
        flags, = struct.unpack("=Q", result)
        if readonly is not None:
            new_flags = flags | BTRFS_READ_ONLY if readonly else flags & ~BTRFS_READ_ONLY
            fcntl.ioctl(fd, 0x4008941A, struct.pack("=Q", new_flags))
        return flags
    finally:
        os.close(fd)


def _mac_flags(root, seal):
    # APFS clones preserve UF_IMMUTABLE. The cache stays sealed while the new
    # checkout must be writable. Never follow a tracked symbolic link.
    paths = [root]
    if not seal:
        os.chflags(root, root.lstat().st_flags & ~IMMUTABLE, follow_symlinks=False)
    for folder, directories, files in os.walk(root, followlinks=False):
        paths.extend(Path(folder) / name for name in directories + files)
    for path in reversed(paths) if seal else paths[1:]:
        info = path.lstat()
        flags = info.st_flags
        if not seal and not flags & IMMUTABLE:
            raise Ineligible("unsealed APFS checkout entry")
        new_flags = flags | IMMUTABLE if seal else flags & ~IMMUTABLE
        os.chflags(path, new_flags, follow_symlinks=False)
        if not seal and (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            os.utime(path, follow_symlinks=False)


def _discard(root):
    if _missing(root):
        return
    if DARWIN:
        for folder, directories, files in os.walk(root, followlinks=False):
            for path in [Path(folder), *[Path(folder) / name for name in directories + files]]:
                info = path.lstat()
                if info.st_flags & IMMUTABLE:
                    os.chflags(path, info.st_flags & ~IMMUTABLE, follow_symlinks=False)
    elif root.lstat().st_ino == 256:
        try:
            _create_subvolume(root, delete=True)
            return
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise
            sealed = _btrfs_flags(root) & BTRFS_READ_ONLY
            if error.errno == errno.EROFS and not sealed:
                raise
            if sealed:
                _btrfs_flags(root, readonly=False)
            if error.errno == errno.EROFS:
                # Some kernels require write access to the subvolume root
                # even on mounts that allow unprivileged snapshot deletion.
                try:
                    _create_subvolume(root, delete=True)
                    return
                except PermissionError:
                    pass
            # Mounts without user_subvol_rm_allowed still let the owner empty
            # the writable subvolume and remove it with normal rmdir.
    shutil.rmtree(root)


def _lock(directory):
    fd = os.open(directory / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Ineligible("unsafe seed lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _native_clone(source, destination, entries):
    if DARWIN:
        if not source.lstat().st_flags & IMMUTABLE:
            raise Ineligible("unsealed APFS checkout root")
        _os_result(LIBC.clonefile(os.fsencode(source), os.fsencode(destination), 3))
        _mac_flags(destination, seal=False)
    else:
        if not _btrfs_flags(source) & BTRFS_READ_ONLY:
            raise Ineligible("writable Btrfs seed")
        if entries < 384:
            # An ioctl per file avoids the filesystem-wide snapshot
            # transaction delay on byte-heavy trees with few paths.
            subprocess.run(["cp", "-a", "--reflink=always", "--", source, destination],
                           check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        else:
            _create_subvolume(destination, source)
        # Checkout files should be newer than builds made after the seed was
        # prepared. Restamp only the clone and never follow a tracked symlink.
        pending = [destination]
        while pending:
            with os.scandir(pending.pop()) as children:
                for child in children:
                    if child.is_dir(follow_symlinks=False):
                        pending.append(child.path)
                    elif child.is_symlink() or child.is_file(follow_symlinks=False):
                        os.utime(child.path, follow_symlinks=False)


def _listed(git, repo, target):
    listing = _git(git, repo, "worktree", "list", "--porcelain", "-z")
    return b"worktree " + os.fsencode(target) in listing.stdout.split(b"\0")


def _read_index(bundle):
    _assert_private(bundle)
    path = bundle / "index"
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o400):
        raise Ineligible("unsealed Git index")
    data = path.read_bytes()
    if (len(data) < 12 or data[:4] != b"DIRC"
            or hashlib.sha256(data).hexdigest() != (bundle / "index.sha256").read_text()):
        raise Ineligible("Git index checksum mismatch")
    return data


def warm(repo, cache_dir, ref="HEAD", *, git="git"):
    """Prepare a bounded, private seed for the exact current tree."""
    repo = Path(repo).resolve()
    try:
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _assert_private(cache_dir)
        if _inherits_acl(cache_dir):return False
        mode = _mount_mode(cache_dir)
        checkout = _inspect(git, repo, ref, mode)
        cache = _cache_path(cache_dir, checkout.common, create=True)
        with _lock(cache):
            bundle = cache / checkout.key
            if bundle.is_dir():
                return True
            with tempfile.TemporaryDirectory(dir=cache, prefix=".building-") as name:
                path = Path(name)
                root = path / "tree"
                index = path / "index"
                try:
                    if DARWIN:
                        root.mkdir(mode=mode)
                    else:
                        _create_subvolume(root)
                    root.chmod(mode)
                    env = dict(os.environ, GIT_INDEX_FILE=str(index), GIT_WORK_TREE=str(root),
                               GIT_NO_LAZY_FETCH="1")
                    entries = _git(git, repo, "ls-tree", "-rz", checkout.tree, env=env).stdout
                    rows = entries.split(b"\0")[:-1]
                    if any(row.startswith(b"160000 ") for row in rows):
                        raise Ineligible("tree has Git submodules")
                    if checkout.filters:
                        names = b"".join(row.partition(b"\t")[2] + b"\0" for row in rows)
                        attributes = subprocess.run(
                            [git, "-C", os.fspath(repo), "check-attr", "--source=" + checkout.tree,
                             "-z", "--stdin", "filter"], env=env, input=names,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
                        ).stdout.split(b"\0")
                        if any(value not in (b"unset", b"unspecified") for value in attributes[2::3]):
                            raise Ineligible("tree selects a Git checkout filter")
                    _private_git(git, repo, "read-tree", checkout.tree, env=env)
                    # Retain read-tree's empty stat data. Btrfs snapshots can
                    # preserve seed inode and timestamps, but the published
                    # index is newer. Git must verify contents before it caches
                    # metadata from the actual worktree.
                    _private_git(git, repo, "checkout-index", "--all", env=env)
                    if _inspect(git, repo, ref, mode) != checkout:
                        raise Ineligible("checkout inputs changed while preparing")
                    index.chmod(0o400)
                    (path / "index.sha256").write_text(hashlib.sha256(index.read_bytes()).hexdigest())
                    if DARWIN:
                        _mac_flags(root, seal=True)
                    else:
                        _btrfs_flags(root, readonly=True)
                    _rename_new(path, bundle)
                finally:
                    _discard(root)
            others = [item for item in cache.iterdir() if re.fullmatch(r"[0-9a-f]{64}", item.name)
                      and item != bundle and item.is_dir() and not item.is_symlink()]
            for obsolete in sorted(others, key=lambda item: item.stat().st_mtime_ns, reverse=True)[CACHE_LIMIT - 1:]:
                _discard(obsolete / "tree")
                shutil.rmtree(obsolete)
            return True
    except (OSError, Ineligible, subprocess.SubprocessError):
        return False


def _rollback(git, repo, registration, admin):
    result = _private_git(git, repo, "worktree", "remove", "--force", "--force", "--",
                          registration, check=False)
    if result.returncode or not _missing(registration) or not _missing(admin):
        raise SeedError(f"Retained an incomplete worktree at {registration}")


def _admin(registration, common):
    data = (registration / ".git").read_bytes()
    if not data.startswith(b"gitdir: ") or not data.endswith(b"\n"):
        raise SeedError(f"Could not read Git registration at {registration}")
    admin = _path(data[8:-1])
    info = admin.lstat()
    if (admin.parent != common / "worktrees" or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()):
        raise SeedError(f"Unexpected Git registration at {registration}")
    return admin


def _publish_gitdir(admin, registration, target):
    """Retarget just this worktree's Git-created absolute back-pointer."""
    gitdir = admin / "gitdir"
    if (not stat.S_ISREG(gitdir.lstat().st_mode)
            or gitdir.read_bytes() != os.fsencode(registration / ".git") + b"\n"
            or (target / ".git").read_bytes() != (registration / ".git").read_bytes()):
        raise SeedError(f"Git registration changed while publishing {target}")
    lock = admin / "gitdir.lock"
    with lock.open("xb") as handle:
        try:
            handle.write(os.fsencode(target / ".git") + b"\n")
            handle.flush()
            os.replace(lock, gitdir)
        finally:
            if not _missing(lock):
                lock.unlink()


def _emit(stream, data):
    if data:
        if hasattr(stream, "buffer"):
            stream.buffer.write(data)
            stream.buffer.flush()
        else:
            stream.write(os.fsdecode(data))


def try_add(repo, target, ref, cache_dir, *, git="git", create_branch=None,
            detach=False, quiet=False, locked=False, reason=None):
    """Return True when published, False on safe fallback, or raise SeedError."""
    repo = Path(repo).resolve()
    target = Path(target)
    if (create_branch is not None or not target.name or target.name in (".", "..")
            or reason is not None and not locked):
        return False
    stage = None
    prepared = None
    retain_stage = False
    try:
        parent = target.parent.resolve(strict=True)
        target = parent / target.name
        if not _missing(target) or parent.stat().st_mode & stat.S_ISGID:
            return False
        if _inherits_acl(parent):
            return False

        # Build all files in a private sibling. The published pathname is never
        # passed to a cleanup command that could erase another process's work.
        stage = Path(tempfile.mkdtemp(dir=parent, prefix=".strata-worktree-"))
        registration_root = stage / "registration"
        registration_root.mkdir()
        mode = stat.S_IMODE(registration_root.stat().st_mode)
        checkout = _inspect(git, repo, ref, mode)
        cache = _cache_path(cache_dir, checkout.common)
        bundle = cache / checkout.key
        prepared = stage / "prepared"
        with _lock(cache):
            if DARWIN and (bundle / "tree").stat().st_gid != registration_root.stat().st_gid:
                return False
            index = _read_index(bundle)
            entries, = struct.unpack(">I", index[8:12])
            _native_clone(bundle / "tree", prepared, entries)

        if not _missing(target) or _listed(git, repo, target) or _inspect(git, repo, ref, mode) != checkout:
            return False
        expected_head = None
        if not detach and ref != "HEAD":
            expected_head = "refs/heads/" + ref
            symbolic = _git(git, repo, "rev-parse", "--symbolic-full-name", "--verify", ref)
            if symbolic.stderr or symbolic.stdout.rstrip(b"\n") != os.fsencode(expected_head):
                return False

        registration = registration_root / target.name
        options = ["--no-checkout", "--lock"]
        if reason is not None:
            options.append("--reason=" + reason)
        if detach:
            options.append("--detach")
        if quiet:
            options.append("--quiet")
        # A detached worktree can use the already-resolved object ID. Git still
        # owns all branch occupancy checks for attached worktrees.
        start = ref if expected_head else checkout.commit
        retain_stage = True
        result = _private_git(git, repo, "worktree", "add", *options, "--", registration, start, check=False)
        if result.returncode:
            if not _missing(registration) or _listed(git, repo, registration):
                raise SeedError(f"Git did not finish the worktree registration at {registration}")
            retain_stage = False
            return False

        admin = _admin(registration, checkout.common)
        try:
            head = (admin / "HEAD").read_bytes().rstrip(b"\n")
            expected = b"ref: " + os.fsencode(expected_head) if expected_head else checkout.commit.encode()
            resolved = _git(git, registration, "rev-parse", "--verify", "HEAD").stdout.rstrip(b"\n")
            if head != expected or resolved != checkout.commit.encode():
                raise Ineligible("branch moved during registration")
            with (admin / "index").open("xb") as handle:
                handle.write(index)
            _private_git(git, registration, "update-ref", "--no-deref", "-m",
                         "reset: updating ORIG_HEAD", "ORIG_HEAD", checkout.commit)
            if expected_head:
                # Compare-and-set is a no-op for the branch tip. Git writes
                # reflogs without resetting a branch that moved concurrently.
                _private_git(git, registration, "update-ref", "-m", "reset: moving to HEAD",
                             "HEAD", checkout.commit, checkout.commit)
            summary = b""
            if not quiet:
                summary = _git(git, registration, "log", "-1", "--format=%h%x20%s", checkout.commit).stdout
            # A Btrfs snapshot is a separate subvolume, so rename from the
            # registration directory into it may fail with EXDEV.
            with (prepared / ".git").open("xb") as handle:
                handle.write((registration / ".git").read_bytes())
            _rename_new(prepared, target)
        except (OSError, Ineligible, subprocess.SubprocessError):
            _rollback(git, repo, registration, admin)
            retain_stage = False
            return False

        # Never run broad repair during creation: it can rewrite other broken
        # worktree registrations. Keep the owned Git record on any failure.
        try:
            _publish_gitdir(admin, registration, target)
            if not locked:
                _git(git, repo, "worktree", "unlock", "--", target)
        except (OSError, subprocess.SubprocessError) as error:
            raise SeedError(f"Worktree was published at {target}. Inspect Git worktree registration before retrying.") from error
        retain_stage = False
        _emit(sys.stderr, result.stderr)
        _emit(sys.stdout, result.stdout)
        if summary:
            _emit(sys.stdout, b"HEAD is now at " + summary)
        return True
    except (OSError, Ineligible, subprocess.SubprocessError) as error:
        if retain_stage:
            raise SeedError(f"Retained worktree recovery data at {stage}") from error
        return False
    finally:
        if stage is not None and not retain_stage:
            if prepared is not None:
                _discard(prepared)
            shutil.rmtree(stage)
