"""Exercise packaged T3 native checkout with stock and private seeded Cargo builds."""
import argparse
import concurrent.futures
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request

BENCH = Path(__file__).resolve().parents[3]
BUILD_STUDY = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BUILD_STUDY), str(BUILD_STUDY / "mac"),
                str(BENCH / "results/checkout-macos-rc2/harness/t3")]

from cache_trial_mac import SYSTEM_PATH, clone_id, digest, measure, output, write
from persistent import connection
from zerocopy_trial import NAME, VERSION, build

T3_VERSION = "t3 v0.1.14-nightly.20261128.5413"
T3_SHA256 = "d87544dd9f34ec6337c74e01a684a2dd97de10f75b37e9d8f8d4d7aca5c2a1fe"
CRATE_SHA256 = "cba8a86aee14fc8cc6c208af60854b3d4ab7185a9a369a12c648faa2716ff42a"


def now():
    return time.monotonic_ns()


def milliseconds(start):
    return round((now() - start) / 1e6, 2)


def choose_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def service(t3, profile, repo, env, port, log):
    cmd = [t3, "--host", "127.0.0.1", "--port", str(port), "--base-dir", profile,
           "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]
    with log.open("wb") as stream, subprocess.Popen(
        cmd, cwd=repo, env=env, stdout=stream, stderr=subprocess.STDOUT
    ) as process:
        try:
            deadline = time.monotonic() + 25
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/.well-known/t3/environment", timeout=1
                    ) as response:
                        descriptor = json.load(response)
                    break
                except OSError:
                    time.sleep(0.05)
            else:
                raise RuntimeError(f"private T3 failed to start, see {log}")
            yield descriptor
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def run_arm(root, args, seeded, server_log):
    setup = now()
    repo, profile, home, seed, registry = (
        root / name for name in ("fixture", "profile", "home", "seed", "registry")
    )
    env = dict(PATH=f"{args.cargo.parent}:{SYSTEM_PATH}", HOME=str(home), ZDOTDIR=str(home),
               SHELL="/bin/zsh", DO_NOT_TRACK="1", T3CODE_HOME=str(profile), CARGO_HOME=str(registry),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", LANG="C.UTF-8",
               GIT_AUTHOR_DATE="2000-01-01T00:00:00Z", GIT_COMMITTER_DATE="2000-01-01T00:00:00Z")
    home.mkdir()
    write(home / ".zprofile", f"export PATH={env['PATH']}\n")
    shutil.copytree(args.registry, registry)

    def command(*cmd, cwd=root):
        return output(list(cmd), cwd, env)

    def code(tree, value):
        write(tree / "src/main.rs", 'use zerocopy::IntoBytes; '
              f'fn main() {{ println!("{{}} {{}}", {value}, [98u8,99].as_bytes()[0]); }}\n')

    command("git", "init", "-qb", "main", repo)
    write(repo / "Cargo.toml", '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
          f'[dependencies]\n{NAME}="={VERSION}"\n')
    code(repo, 11)
    write(repo / ".gitignore", "/target/\n")
    command("cargo","generate-lockfile","--offline",cwd=repo)
    lock = repo / "Cargo.lock"
    assert any(r["name"] == NAME and r["checksum"] == CRATE_SHA256
               for r in tomllib.loads(lock.read_text())["package"])
    command("git","add",".",cwd=repo)
    command("git","-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
            "commit","-qm","fixture",cwd=repo)
    head = command("git","rev-parse","HEAD",cwd=repo)
    setup_repo_ms = milliseconds(setup)
    port = choose_port()
    scope_flags = [v for scope in ("source-control:write","filesystem:read","orchestration:read","settings:write")
                   for v in ("--scope",scope)]
    cache = profile / "caches/worktree-checkouts"

    def published():
        return sorted(f.parent / "files" for f in cache.glob("*/*/directories")
                      if (f.parent / "index").is_file())

    def status(tree):
        return command("git", "status", "--porcelain=v1", "--untracked-files=all", cwd=tree)

    def product(tree):
        return command(tree / "target/release/app", cwd=tree)

    def artifact(path):
        return dict(inode=path.stat().st_ino, sha256=digest(path), clone=clone_id(path))

    paths, rows, native_info, libraries = [], [], [], []
    preparation, seed_library = None, None
    with service(args.t3,profile,repo,env,port,server_log) as descriptor:
        assert descriptor["capabilities"]["fastWorktreeCheckout"] is True
        token = command(args.t3,"auth","session","issue",*scope_flags,"--ttl","15m","--token-only",
                        "--base-dir",profile)
        with connection(args.node,env,port,token) as rpc:
            def call(tag, payload):
                response = rpc(tag,payload)
                assert response["_tag"] == "Success", (tag, response["_tag"])
                return response["value"], response["labTiming"]["request_reply_ms"]

            default,_ = call("server.getSettings",{})
            assert default["fastWorktreeCheckout"] is False
            call("server.updateSettings",{"patch":{"fastWorktreeCheckout":True}})
            enabled,_ = call("server.getSettings",{})
            assert enabled["fastWorktreeCheckout"] is True and not published()
            setup_end_to_end_ms = milliseconds(setup)
            total_start = now()
            for number in range(args.count):
                already_published = bool(published())
                start = now()
                result,rpc_ms = call("vcs.createWorktree",
                                     {"cwd":str(repo),"refName":"main","newRefName":f"fixture-{number}","path":None})
                rpc_controller_ms = milliseconds(start)
                tree = Path(result["worktree"]["path"]).resolve(strict=True)
                assert tree.parent == profile / "worktrees/fixture"
                assert tree not in paths and not (tree/"target").exists()
                status_start = now()
                assert status(tree) == ""
                status_ms = milliseconds(status_start)
                preparation_ms = None
                if seeded and number == 0:
                    prep_start = now()
                    preparation,_ = build(repo,dict(env,CARGO_BUILD_BUILD_DIR=str(seed)), "release",only=True)
                    preparation_ms = milliseconds(prep_start)
                    assert not preparation["dependency_fresh"]
                    (seed_library,) = (seed/"release/deps").glob("libzerocopy-*.rlib")
                clone = None
                if seeded:
                    clone,_ = measure(["/bin/cp","-cRp",seed,tree/"target"],root,env)
                stats,library = build(tree,env,"release")
                assert product(tree) == "11 98"
                ready_ms = milliseconds(start)
                assert stats["dependency_fresh"] == seeded and library.is_relative_to(tree/"target")
                paths.append(tree)
                libraries.append(library)
                rows.append(dict(number=number, rpc_ms=rpc_ms, rpc_controller_ms=rpc_controller_ms,
                                 first_git_status_ms=status_ms, preparation_ms=preparation_ms,
                                 clone=clone, cargo=stats, through_runnable_ms=ready_ms))
                native_info.append((already_published,published()))
            total_ms = milliseconds(total_start)

        checks = []
        tracked = ("Cargo.toml","Cargo.lock","src/main.rs")
        for index, (tree, proof) in enumerate(zip(paths,native_info)):
            before,entries = proof
            assert len(entries) == 1 and before == (index > 0)
            files = {}
            for rel in tracked:
                original,checkout = entries[0]/rel,tree/rel
                assert checkout.read_bytes() == original.read_bytes()
                cached_id = clone_id(original).get("id", 0)
                tree_id = clone_id(checkout).get("id", 0)
                assert cached_id > 0 and tree_id > 0 and (cached_id == tree_id) == before
                assert checkout.stat().st_ino != original.stat().st_ino
                files[rel] = dict(cache_clone_id=cached_id, checkout_clone_id=tree_id)
            assert status(tree) == "" and command("git","rev-parse","HEAD",cwd=tree) == head
            checks.append(dict(cache_published_before=before, observed_native_hit=before, files=files,
                               pristine_after_build=True, result="11 98"))
        dep = [artifact(p) for p in libraries]
        assert len({row["inode"] for row in dep}) == len(dep)
        donor = artifact(seed_library) if seeded else None
        if seeded:
            assert all(row["sha256"] == donor["sha256"] and row["clone"]["id"] == donor["clone"]["id"]
                       and row["inode"] != donor["inode"] for row in dep)
        a,b = paths[:2]
        code(a,12)
        code(b,13)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            runs=[pool.submit(build, tree, env, "release") for tree in (a,b)]
            edited_builds = [job.result()[0] for job in runs]
        edited_outputs = [product(tree) for tree in (a,b)]
        assert edited_outputs == ["12 98","13 98"]
        assert status(a) == status(b) == "M src/main.rs"
        assert status(repo) == "" and all(status(tree) == "" for tree in paths[2:])
        assert all(product(tree) == "11 98" for tree in paths[2:])
    return dict(policy="seed" if seeded else "stock", native_fast_checkout=enabled["fastWorktreeCheckout"],
                setup_repo_ms=setup_repo_ms, setup_through_ready_rpc_ms=setup_end_to_end_ms,
                total_create_status_build_run_ms=total_ms, fixture_commit=head, lock_sha256=digest(lock),
                preparation=preparation, native_checks=checks, worktrees=rows,
                dependency_artifacts=dep, seed_artifact=donor, edited_builds=edited_builds,
                edited_outputs=edited_outputs, browser_thread_open="not measured")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("t3","cargo","node","registry","parent","output"):
        parser.add_argument("--"+flag,type=Path,required=True)
    parser.add_argument("--count",default=4,type=int)
    args = parser.parse_args()
    t3_version = output([args.t3,"--version"], args.parent, os.environ)
    binary_sha256 = digest(args.t3)
    assert t3_version == T3_VERSION and binary_sha256 == T3_SHA256
    used_device = output(["/bin/df","-P",args.parent],args.parent,os.environ).splitlines()[-1].split()[0]
    assert "APFS" in output(["/usr/sbin/diskutil","info",used_device],args.parent,os.environ)
    report=dict(t3_version=t3_version,t3_sha256=binary_sha256, filesystem="APFS",
                cargo=output([args.cargo,"-V"],args.parent,os.environ),
                git=output(["/opt/homebrew/bin/git","--version"],args.parent,os.environ),
                macos=output(["/usr/bin/sw_vers","-productVersion"],args.parent,os.environ), runs=[])
    for i,seeded in enumerate((False,True,True,False)):
        with tempfile.TemporaryDirectory(dir=args.parent) as tmp:
            row=run_arm(Path(tmp), args, seeded, args.parent / f"t3-arm-{i}.log")
            report["runs"].append(row)
            args.output.write_text(json.dumps(report,indent=2)+"\n")
            print(row["policy"],row["total_create_status_build_run_ms"],flush=True)


if __name__ == "__main__":
    main()
