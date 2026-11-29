"""Verify independent writable forks with native Linux readers."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
LAB = runpy.run_path(str(HERE.parent / "verify.py"))
run, digest, attrs = (LAB[key] for key in ("run", "digest", "attrs"))
COUNT = LAB["COUNT"]
PIN = "c41ea5dce74aa676aa12f05098f1f085dceaf699"


def fork(args, source, dest, storage):
    result = subprocess.run([args.candidate, "fork", source, dest],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value["outcome"] == "unchanged" and value["capture"]["forked"]
    assert value["capture"]["checkpoint_storage"] == storage
    encoded = (dest/"reopen.json").read_bytes()
    assert value == json.loads(encoded)
    assert hashlib.sha256(encoded).digest() == (dest/"reopen.sha256").read_bytes()
    assert Path(value["checkpoint"]).parent == Path(value["layers"]).parent == dest
    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    assert stat.S_IMODE(Path(value["checkpoint"]).stat().st_mode) == 0o400
    return value


def reject(args, source, dest, hint, *, other_namespace=False, occupied=False):
    command = [args.candidate, "fork", source, dest]
    if other_namespace:
        command = ["unshare", "-m", "--", *command]
    result = subprocess.run(command, capture_output=True, text=True, timeout=35)
    assert result.returncode == 1 and hint in result.stderr, result.stderr
    if occupied:
        assert [item.name for item in dest.iterdir()] == ["sentinel"]
        assert (dest/"sentinel").read_text() == "keep\n"
    else:
        assert not dest.exists()
    assert not list(dest.parent.glob(".anton-fork-*"))
    return dict(exit_code=result.returncode, unchanged_destination=True, staging_removed=True)


def corruptions(args, zone, original):
    controls = {}
    for key, hint in (("archive", "reopen archive changed"),
                      ("base_metadata", "sidecar checksum mismatch"),
                      ("checkpoint", "sidecar checksum")):
        source = zone/key
        source.mkdir()
        wrong = source/"corrupted"
        shutil.copyfile(original[key], wrong)
        with wrong.open("r+b") as file:
            offset = 0 if key == "archive" else 50
            file.seek(offset)
            old = file.read(1)
            file.seek(offset)
            file.write(bytes([old[0] ^ 1]))
        raw = json.dumps(original | {key:str(wrong)}).encode()
        (source/"reopen.json").write_bytes(raw)
        (source/"reopen.sha256").write_bytes(hashlib.sha256(raw).digest())
        if key != "archive":
            assert wrong.read_bytes()[-32:] == Path(original[key]).read_bytes()[-32:]
        controls[key] = reject(args, source, zone/f"{key}-not-published", hint)
    return controls


def inside(args, root):
    source, runtime, keep = (root/part for part in ("source", "runtime", "retention"))
    runtime.mkdir()
    keep.mkdir()
    managed, compact = keep/"managed", keep/"compact"
    managed.mkdir()
    compact.mkdir(mode=0o700)
    spec = json.loads((source/"fixture.json").read_text())
    relative, initial, edits = (spec[key] for key in ("relative", "attrs", "edits"))
    assert (os.geteuid(), os.getegid()) == (0, 0)
    for row in [*initial, *(edit["new"] for edit in edits)]:
        row.update(uid=0, gid=0)
    basis = source/"base"
    dirs = [{name: attrs(basis/f"tree-{i:02}"/name)
             for name in ("target", "target/release", "target/release/deps")}
            for i in range(COUNT)]
    first = [edits[0]["new"], *initial[1:]]
    latest = [edits[0]["new"], edits[1]["new"], *initial[2:]]
    versions = (("latest", latest, (0, 1)), ("rollback-0", first, (0,)), ("rollback-1", latest, (0, 1)))
    sizes, stock = LAB["create_native"](source, root/"stock", relative, dirs, edits, versions)
    trees = LAB["setup_workspace"](managed/"worktrees")
    apps = {"stock": LAB["compile_app"](args, runtime, stock[0], relative)}
    (managed/"profiles").mkdir()
    for name in ("base.anton", "base-meta", "seed.side", "original-layers"):
        (source/name).rename(managed/name)
    original, g1, g2 = (managed/name for name in ("original-layers", "generation-1", "generation-2"))
    r0, r1 = compact/"rollback-0", compact/"rollback-1"

    def view(tag, gen=None):
        return LAB["mount"](args, runtime, managed, tag, gen)

    def overlay(trees, lower, layers):
        return LAB["QUAL"]["overlays"](trees, lower, Path(layers))

    def verify(trees, lower, state, checkpoint=None):
        LAB["verify_tree_state"](trees, lower, relative, dirs, state, checkpoint or state)

    denied = {}
    with view("seed") as (lower, _):
        with overlay(trees, lower, original):
            verify(trees, lower, initial)
            LAB["changed"](trees[0]/relative, edits[0])
            verify(trees, lower, first, initial)
    direct0 = LAB["receipt"](args, ["close", managed/"base.anton", managed/"seed.side", original,
                                   g1, "--base-metadata", managed/"base-meta"], g1, "checkpointed")
    source0 = Path(direct0["checkpoint"])
    source0.chmod(0o400)
    sealed0 = fork(args, g1, r0, "hardlink")
    assert Path(sealed0["checkpoint"]).samefile(source0)
    assert Path(sealed0["checkpoint"]).stat().st_nlink == 2
    assert not Path(sealed0["layers"]).samefile(direct0["layers"])
    with view("first", g1) as (lower, _):
        with overlay(trees, lower, direct0["layers"]):
            denied["active_other_namespace"] = reject(args, g1, compact/"active-absent",
                                                        "layers directory lock", other_namespace=True)
            verify(trees, lower, first)
            LAB["changed"](trees[1]/relative, edits[1])
    denied["dirty_native_payload"] = reject(args, g1, compact/"dirty-absent", "native payload")
    direct1 = LAB["receipt"](args, ["close-next", g1, g2], g2, "checkpointed")
    source1 = Path(direct1["checkpoint"])
    assert stat.S_IMODE(source1.stat().st_mode) & 0o200
    sealed1 = fork(args, g2, r1, "copy")
    assert not Path(sealed1["checkpoint"]).samefile(source1)
    assert not Path(sealed1["layers"]).samefile(direct1["layers"])
    assert digest(Path(sealed1["checkpoint"])) == digest(source1)

    occupied = compact/"occupied"
    occupied.mkdir()
    (occupied/"sentinel").write_text("keep\n")
    denied["occupied_destination"] = reject(args, g2, occupied, "generation already exists", occupied=True)
    shutil.rmtree(occupied)
    denied["destination_inside_source"] = reject(args, g2, g2/"inside", "outside the source generation")
    upper = Path(sealed0["layers"])/"upper-00"
    old = stat.S_IMODE(upper.stat().st_mode)
    upper.chmod(old ^ 0o020)
    denied["unsupported_root_attributes"] = reject(args, r0, compact/"root-absent", "directory mode")
    upper.chmod(old)

    for tag, gen, layers, state, backing in (
        ("old-0", None, original, first, initial),
        ("old-1", g1, direct0["layers"], latest, first),
        ("latest", g2, direct1["layers"], latest, latest),
    ):
        with view(tag, gen) as (lower, _):
            with overlay(trees, lower, layers):
                apps[tag] = LAB["prepare_profile"](args, managed, runtime, trees[-1], lower, relative, tag)
                verify(trees, lower, state, backing)
    sizes["original_rollback_retention"] = LAB["allocation"](managed)
    assert sizes["original_rollback_retention"]["breakdown"]["native_upper_files"]["inodes"] == 2
    corrupt = runtime/"corrupt"
    corrupt.mkdir()
    denied["altered_input_checksums"] = corruptions(args, corrupt, sealed1)
    for tag, gen, saved, state in (("before-retire-0", r0, sealed0, first),
                                    ("before-retire-1", r1, sealed1, latest)):
        with view(tag, gen) as (lower, _):
            with overlay(trees, lower, saved["layers"]):
                verify(trees, lower, state)
    sizes["coexist_before_retirement"] = LAB["allocation"](keep)
    assert sizes["coexist_before_retirement"]["hardlink_aliases"] == 1
    for path in (original, g1, managed/"seed.side"):
        LAB["scoped_remove"](root, path)
    assert Path(sealed0["checkpoint"]).stat().st_nlink == 1
    for tag, gen, saved, state in (("fork-0", r0, sealed0, first),
                                    ("fork-1", r1, sealed1, latest),
                                    ("latest-after-retire", g2, direct1, latest)):
        with view(tag, gen) as (lower, _):
            with overlay(trees, lower, saved["layers"]):
                apps[tag] = LAB["compile_app"](args, runtime, trees[0], relative)
                verify(trees, lower, state)
    sizes["fork_retention"] = LAB["allocation"](keep)
    assert "native_upper_files" not in sizes["fork_retention"]["breakdown"]
    assert sizes["fork_retention"]["breakdown"]["checkpoint_sidecars"]["inodes"] == 3

    other = LAB["setup_workspace"](runtime/"parallel")
    plain = (basis/"tree-01"/relative).read_bytes()
    stamp = "1700000201"
    content_hash = hashlib.sha256(plain[:16]+stamp.encode().ljust(12)+plain[28:]).hexdigest()
    new = latest[1] | dict(sha256=content_hash, mode=0o644, mtime_ns=LAB["APP"]["STAMP"]+300000)
    edited = [latest[0], new, *latest[2:]]
    checkpoint_hashes = [(Path(row["checkpoint"]), digest(Path(row["checkpoint"])))
                         for row in (sealed0, sealed1, direct1)]
    with view("parallel-latest", g2) as (left, _), view("parallel-fork", r1) as (right, _):
        with overlay(trees, left, direct1["layers"]), overlay(other, right, sealed1["layers"]):
            LAB["changed"](other[1]/relative, dict(timestamp=stamp, new=new))
            verify(trees, left, latest)
            verify(other, right, edited, latest)
            apps["private-fork-edit"] = LAB["compile_app"](args, runtime, other[1], relative)
    with view("fork-edit-persisted", r1) as (lower, _):
        with overlay(trees, lower, sealed1["layers"]):
            verify(trees, lower, edited, latest)
    with view("other-fork-unchanged", r0) as (lower, _):
        with overlay(trees, lower, sealed0["layers"]):
            verify(trees, lower, first)
    sizes["fork_retention_after_independent_edit"] = LAB["allocation"](keep)
    assert sizes["fork_retention_after_independent_edit"]["breakdown"]["native_upper_files"]["inodes"] == 1
    assert all(digest(path) == expected for path, expected in checkpoint_hashes)
    assert len({value["executable_sha256"] for value in apps.values()}) == 1
    return dict(state="complete", physical=sizes, applications=apps, rejected=denied,
                fork_checkpoints=[dict(method=row["capture"]["checkpoint_storage"],
                                       logical_bytes=Path(row["checkpoint"]).stat().st_size)
                                  for row in (sealed0, sealed1)],
                mount_reader_verified=True, history_preserved=True,
                only_disposable_native_predecessors_retired=True,
                all_views_verified=dict(files_each=COUNT, directories_each=COUNT*3, views=3),
                latest_and_sibling_independent=True, private_rollback_edit_persisted=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("writer", "packer", "candidate", "mount", "study", "rustc", "inventory", "scratch", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--inside", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    for name, value in vars(args).items():
        if value is not None:
            setattr(args, name, value.resolve(strict=name != "output"))
    if args.inside:
        assert os.readlink("/proc/self/ns/mnt") != os.environ["ANTON_FORK_PARENT"]
        print(json.dumps(inside(args, args.inside)), flush=True)
        return
    assert not args.output.exists()
    assert run("findmnt", "-T", args.scratch, "-n", "-o", "FSTYPE") == "ext4"
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                      GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    env = os.environ | {"ANTON_FORK_PARENT": os.readlink("/proc/self/ns/mnt")}
    fixture = {}
    with tempfile.TemporaryDirectory(prefix="cf-", dir=args.scratch) as name:
        root = Path(name)
        stage = root/"source"
        stage.mkdir()
        LAB["APP"]["prepare"](args, stage, fixture)
        out = subprocess.check_output(["unshare", "-Urnm", "--propagation", "private", "--", sys.executable,
                                        "-B", *sys.argv, "--inside", root], env=env, text=True, timeout=240)
        result = json.loads(out)
    assert not root.exists()
    result.update(baseline_release_source=PIN, filesystem="ext4", kernel=os.uname().release, fixture=fixture,
                  scratch_removed=True, runner_sha256=digest(Path(__file__)),
                  inputs={key:digest(getattr(args,key))
                          for key in ("writer", "packer", "candidate", "mount", "study", "rustc", "inventory")})
    with args.output.open("x") as file:
        json.dump(result, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
