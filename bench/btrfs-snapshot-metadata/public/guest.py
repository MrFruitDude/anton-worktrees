"""Compare ordinary Git and native snapshots on the pinned public 13-tree T3 fixture."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import traceback

import device_io as dio
import queue_guest as vm
import snapshot_helpers as helper
import t3_source_corpus as corpus

ROOT = Path("/fixture")
ENV = helper.ENV | {"GIT_NO_LAZY_FETCH": "1", "GIT_LFS_SKIP_SMUDGE": "1"}
helper.ENV.update(ENV)


def git(repo, *args, env=ENV):
    return helper.git(repo, *args, env=env)


def measure(callback, *, flush=False):
    io = vm.sample()
    start = time.perf_counter()
    cpu = helper.process_cpu()
    value = callback()
    if flush:
        dio.flush(ROOT, True)
    return value, {
        "wall_seconds": time.perf_counter() - start,
        "process_cpu_seconds": helper.process_cpu() - cpu,
        "device": dio.delta(io, vm.sample()),
    }


def stock(repo, target, revision):
    git(repo, "worktree", "add", "-q", "--no-checkout", "--detach", target, revision)
    corpus.sparse_config(target, ENV)
    git(target, "checkout", "-q", "--detach", revision)


def native_status(path, option=None):
    args = ("-c", option) if option is not None else ()
    return git(path, *args, "status", "--porcelain=v1", "--untracked-files=all",
               env=ENV | {"GIT_OPTIONAL_LOCKS": "0"})


def check_trees(all_trees, revisions):
    """Pin actual contents and native Git's clean view, using the established manifest code."""
    manifests, shared = [], None
    count = 0
    for tree, rev in zip(all_trees, revisions, strict=True):
        assert git(tree, "rev-parse", "HEAD") == rev
        assert native_status(tree) == ""
        manifest = corpus.manifest(tree, ENV, verify_contents=True)
        assert manifest["content_mismatches"] == 0
        assert manifest["gitlinks"] == 0
        count += manifest["regular_files"]
        manifests.append({"digest": manifest["index_manifest_sha256"], "files": manifest["regular_files"]})
        candidates = {}
        for name, entry in manifest["entries"].items():
            if (entry["kind"] == "file" and 32768 <= entry["bytes"] <= 131072
                    and name.isascii() and all(ch.isalnum() or ch in "._-/" for ch in name)):
                candidates[name] = (entry["index_oid"], entry["bytes"], entry["sha256"])
        shared = candidates if shared is None else {name: row for name, row in shared.items()
                                                    if candidates.get(name) == row}
    assert count == 78259 and shared
    return manifests, shared


def extent_witness(source, targets, candidates):
    # Choose immutable public paths by name. Record a few matching-size
    # files so the experiment does not depend on one unusually shaped inode.
    witnessed = []
    for name, (_, length, digest) in sorted(candidates.items()):
        base = source / name
        try:
            mapped = helper.mappings(base)
            comparisons = [helper.mappings(tree / name) == mapped for tree in targets]
        except AssertionError:
            continue
        witnessed.append({"path": name, "logical_bytes": length, "sha256": digest,
                          "equal_source_physical_maps": sum(comparisons),
                          "targets_sampled": len(comparisons)})
        if len(witnessed) == 3:
            break
    assert len(witnessed) == 3
    return witnessed


def edit_isolation(repo, targets, seed, witness):
    name, expected = witness["path"], witness["sha256"]
    all_paths = [repo / name, *(target / name for target in targets)]
    if seed is not None:
        all_paths.append(seed / name)
    initial = all_paths[0].read_bytes()
    assert hashlib.sha256(initial).hexdigest() == expected
    assert all(path.read_bytes() == initial for path in all_paths)
    controls = {}
    for k, option in enumerate((None, "core.trustctime=false", "core.checkStat=minimal")):
        target = targets[k]
        path = target / name
        metadata = path.stat()
        time.sleep(1.05)
        with path.open("r+b") as file:
            file.write(bytes([initial[0] ^ 1]))
            file.flush()
            os.fsync(file.fileno())
        os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        immediate = native_status(target, option)
        assert immediate in {"", f"M {name}"}, immediate
        assert native_status(target) == f"M {name}"
        new = path.stat()
        assert (new.st_size, new.st_mtime_ns, new.st_ino, new.st_dev) == (
            metadata.st_size, metadata.st_mtime_ns, metadata.st_ino, metadata.st_dev,
        )
        assert path.read_bytes() == bytes([initial[0] ^ 1]) + initial[1:]
        assert all(peer.read_bytes() == initial for peer in all_paths if peer != path)
        git(target, "restore", "--", name)
        assert path.read_bytes() == initial and native_status(target) == ""
        controls[option or "default"] = {"immediate_detected": bool(immediate),
            "default_detected": True, "peer_bytes_intact": True, "mtime_restored_ns": True}
    return controls


def run():
    assert os.getpid() == 1 and Path("/public-snapshot-vm").exists()
    vm.mount("proc", "/proc", "proc")
    vm.mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        vm.mount("devtmpfs", "/dev", "devtmpfs")
    options = dict(x.split("=", 1) for x in Path("/proc/cmdline").read_text().split() if "=" in x)
    arm, pair = options["arm"], int(options["pair"])
    assert arm in {"stock", "snapshot"}
    Path(ENV["HOME"]).mkdir()

    def mount():
        vm.mount("/dev/vdb", ROOT, "btrfs", 1024)

    def settle():
        dio.flush(ROOT, True)
        if vm.LIB.umount(os.fsencode(ROOT)):
            raise RuntimeError("test volume unmount failed")
        mount()
        values = vm.usage()
        return values | {"total": sum(values.values())}

    mount()
    control = vm.counter_control()
    empty = settle()
    catalog, repo, seed = (ROOT / name for name in ("catalog", "source", "seed"))
    _, catalog_phase = measure(lambda: shutil.copytree("/catalog", catalog, symlinks=True), flush=True)
    catalog_ready = settle()

    def setup():
        helper.cmd("/usr/bin/git", "clone", "--shared", "--no-tags", "--no-checkout", catalog, repo)
        git(repo, "update-ref", "refs/heads/volume-bench", corpus.REVISION)
        git(repo, "symbolic-ref", "HEAD", "refs/heads/volume-bench")
        git(repo, "config", "extensions.worktreeConfig", "true")
        corpus.sparse_config(repo, ENV)
        git(repo, "checkout", "-q", "--detach", corpus.REVISION)

    _, source_phase = measure(setup, flush=True)
    assert (repo / ".git/objects/info/alternates").read_text().strip() == str(catalog / "objects")
    source_ready = settle()
    pinned = corpus.revision_sample(repo, ENV, 12)
    if arm == "snapshot":
        def setup_seed():
            helper.btrfs("subvolume", "create", seed)
            stock(repo, seed, corpus.REVISION)
            assert native_status(seed) == ""
        _, seed_phase = measure(setup_seed, flush=True)
        seed_id = helper.subvol_field(seed, "UUID")
    else:
        seed_phase = None
    seed_ready = settle()
    Path("/proc/sys/vm/drop_caches").write_text("3\n")

    targets, phases = [], []
    for i, head in enumerate(pinned):
        tree = corpus.worktree_path(ROOT, i)
        if arm == "snapshot":
            action = lambda: helper.snapshot(repo, seed, tree, corpus.REVISION, head, corpus.SPARSE, True)
        else:
            action = lambda: stock(repo, tree, head)
        _, created = measure(action)
        status, first = measure(lambda: git(tree, "status", "--porcelain=v1", "--untracked-files=all"))
        assert status == ""
        phases.append({"head": head, "create": created, "first_status": first})
        targets.append(tree)

    _, flushing = measure(lambda: dio.flush(ROOT, True))
    final = settle()
    (manifests, candidates), verification = measure(lambda: check_trees([repo, *targets], [corpus.REVISION, *pinned]))
    if arm == "snapshot":
        assert all(helper.subvol_field(target, "Parent UUID") == seed_id for target in targets)
    witnesses = extent_witness(seed if arm == "snapshot" else repo, targets, candidates)
    edits = edit_isolation(repo, targets, seed if arm == "snapshot" else None, witnesses[0])
    removal = subprocess.run(["/usr/bin/git", "-C", repo, "worktree", "remove", targets[-1]],
                             env=ENV, capture_output=True, timeout=30)
    return {
        "pair": pair, "arm": arm, "sparse_paths": list(corpus.SPARSE),
        "source_head": corpus.REVISION, "revision_sample": pinned,
        "capacity": {"empty": empty, "catalog": catalog_ready, "source": source_ready, "seed": seed_ready, "final": final},
        "over_empty": {name: final[name] - empty[name] for name in final},
        "phases": {"catalog": catalog_phase, "source": source_phase, "seed": seed_phase,
                   "checkout": phases, "final_flush": flushing, "verify_after_accounting": verification},
        "counter_control": control, "verified": True, "manifests": manifests,
        "unchanged_extent_samples": witnesses, "dirty_edit_controls": edits,
        "native_remove": {"ok": removal.returncode == 0, "target_absent": not targets[-1].exists()},
        "shared_git_catalog": True, "native_git": helper.cmd("/usr/bin/git", "--version"),
    }


if __name__ == "__main__":
    try:
        print("RESULT " + json.dumps(run()), flush=True)
    except BaseException:
        traceback.print_exc()
    finally:
        vm.LIB.reboot(0x4321fedc)
