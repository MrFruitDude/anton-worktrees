"""APFS inventory and staged removal for the disposable prepared-cache benchmark."""
from collections import Counter
import ctypes
import hashlib
import os
import stat
import shutil

from t3_builtin_cache import apfs_stream

LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.listxattr.restype = ctypes.c_ssize_t


def inventory(root, groups):
    rows = {}
    for label, paths, excluded in groups:
        totals = Counter(files=0, directories=0, logical_bytes=0, file_allocated_bytes=0,
                         apfs_private_bytes=0, immutable_entries=0)
        seen_clones = {}
        seen_contents = {}
        refcounts = Counter()
        attrs = Counter()
        for path in paths:
            if not (path.exists() or path.is_symlink()):
                continue
            for entry in [path, *path.rglob("*")]:
                if any(candidate == entry or candidate in entry.parents for candidate in excluded):
                    continue
                assert entry.is_relative_to(root), entry
                inf = entry.lstat()
                if stat.S_ISDIR(inf.st_mode):
                    totals["directories"] += 1
                elif stat.S_ISREG(inf.st_mode):
                    totals["files"] += 1
                    totals["logical_bytes"] += inf.st_size
                    clone_id, allocated, private_bytes, references = apfs_stream(entry)
                    totals["file_allocated_bytes"] += allocated
                    totals["apfs_private_bytes"] += private_bytes
                    refcounts[references] += 1
                    if clone_id not in seen_clones:
                        data = entry.read_bytes()
                        assert len(data) == inf.st_size
                        digest = hashlib.sha256(data).hexdigest()
                        seen_clones[clone_id] = allocated
                        seen_contents[digest] = inf.st_size
                else:
                    totals["other_entries"] += 1
                totals["immutable_entries"] += bool(inf.st_flags & 2)
                encoded = os.fsencode(entry)
                size = LIBC.listxattr(encoded, None, 0, 1)
                if size < 0:
                    code = ctypes.get_errno()
                    raise OSError(code, os.strerror(code), str(entry))
                if size:
                    buf = ctypes.create_string_buffer(size)
                    assert LIBC.listxattr(encoded, buf, size, 1) == size, entry
                    attrs.update(name.decode("utf-8") for name in buf.raw.rstrip(b"\0").split(b"\0"))
        rows[label] = dict(totals, distinct_clone_ids=len(seen_clones),
                           distinct_clone_id_allocated_bytes=sum(seen_clones.values()),
                           distinct_content_sha256_count=len(seen_contents),
                           distinct_content_logical_bytes=sum(seen_contents.values()),
                           file_clone_refcounts=dict(refcounts), xattrs=dict(attrs))
    return rows


def groups(profile, repo, home, state, cache, trees):
    return [
        ("checkout_trees", trees, ()),
        ("linked_git_admin", [repo / ".git/worktrees"], ()),
        ("source_git", [repo / ".git"], (repo / ".git/worktrees",)),
        ("source_payload", [repo], (repo / ".git",)),
        ("cache", [cache], ()),
        ("anton_other", [state], (cache,)),
        ("profile_other", [profile], (cache, profile / "worktrees/fixture")),
        ("home_codex", [home / ".codex"], ()),
        ("home_npm", [home / ".npm"], ()),
        ("home_other", [home], (home / ".codex", home / ".npm")),
    ]


def remove_stages(root, trees, indexes, git, repo, worktrees, measure):
    for path in indexes:
        assert path.is_relative_to(repo / ".git/worktrees") and path.name == "index", path
        path.unlink()
    assert not any(p.exists() for p in indexes)
    measure("after_linked_indexes_unlinked")
    for tree in trees:
        assert tree.parent == root / "profile/worktrees/fixture"
        shutil.rmtree(tree)
    assert not any(tree.exists() for tree in trees)
    assert worktrees() == {str(tree) for tree in [repo, *trees]}
    measure("after_checkout_directories_removed")
    git(repo, "worktree", "prune", "--expire", "now")
    git(repo, "branch", "-d", "--", *(f"bench-{i:02d}" for i in range(len(trees))))
    assert worktrees() == {str(repo)}
    measure("after_git_admin_and_branch_cleanup")
