"""Run a real Rust compile and link in the packaged T3 WebSocket terminal."""
import argparse
from contextlib import contextmanager, ExitStack
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
WORKING_SET = runpy.run_path(str(HERE.parent / "working-set" / "run.py"))
COMPILER = WORKING_SET["COMPILER"]
CAPACITY = COMPILER["capacity"]
FIXTURE = COMPILER["fixture"]
MOUNT = FIXTURE.mount_replay
T3 = FIXTURE.thread_open
HOLDOUT = FIXTURE.holdout
ORDERS = tuple(permutations(("native", "on-demand", "primed")))
GROUPS = 4


def now_ms():
    return time.monotonic_ns() / 1e6


def run(*args, **kwargs):
    return subprocess.check_output(args, timeout=90, text=True, **kwargs).strip()


@contextmanager
def profile(args, root, selected):
    for name in ("home", "tmp"):
        (root / name).mkdir()
    repo, prof = root / "fixture", root / "profile"
    paths = "/usr/bin:/bin"
    FIXTURE.build_fixture(repo, 8, 4096, paths)
    env = dict(HOME=str(root / "home"), PATH=paths, LANG="C.UTF-8", SHELL="/bin/bash",
               DO_NOT_TRACK="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               T3CODE_HOME=str(prof), TMPDIR=str(root / "tmp"))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env[name] = str(root / name.lower())
    port = T3.port()
    url = f"http://127.0.0.1:{port}/.well-known/t3/environment"
    server = [args.t3, "--host", "127.0.0.1", "--port", str(port), "--base-dir", prof,
              "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]

    def token(*scopes):
        flags = [value for scope in scopes for value in ("--scope", scope)]
        return run(args.t3, "auth", "session", "issue", *flags,
                   "--ttl", "10m", "--token-only", "--base-dir", prof, env=env)

    trees, create_ms = [], []
    with T3.service(server, root / "provision.log", repo, env) as child:
        version = FIXTURE.wait_t3(url, child)["serverVersion"]
        cred = token("source-control:write", "filesystem:read")
        for i in range(GROUPS):
            request = dict(port=port, token=cred, tag="vcs.createWorktree",
                           payload=dict(cwd=str(repo), refName="main", newRefName=f"bench-{i}", path=None))
            started = now_ms()
            response = json.loads(run("/usr/bin/node", T3.BENCH / "rpc.mjs",
                                      input=json.dumps(request), env=env))
            create_ms.append(now_ms() - started)
            assert response["_tag"] == "Success"
            tree = Path(response["value"]["worktree"]["path"]).resolve(strict=True)
            assert tree.parent == prof / "worktrees" / "fixture" and tree not in trees
            (tree / "target").mkdir()
            trees.append(tree)
    db, = prof.rglob("statev2.sqlite")
    HOLDOUT.insert_transcripts(db, trees, 0)
    started = now_ms()
    with T3.service(server, root / "terminal.log", repo, env) as child:
        assert FIXTURE.wait_t3(url, child)["serverVersion"] == version
        ready = now_ms() - started
        cred = token("terminal:operate")
        yield trees, env, dict(port=port, token=cred, threadId=f"fixture-{selected}"), dict(
            t3_version=version, profile_reopen_ms=ready, t3_worktree_create_ms=create_ms)


def run_terminal(args, root, tree, relative, sock, rpc, env, builds):
    config = root / "consumer.json"
    config.write_text(json.dumps(dict(cwd=str(tree), root=str(root), relative=relative,
                                     rustc=str(args.rustc), socket=str(sock) if sock else None)))
    (root / "consumer.rs").write_text(COMPILER["SOURCE"])
    command = shlex.join(["/usr/bin/python3", "-B", str(HERE / "consumer.py"), str(config)])
    request = rpc | dict(cwd=str(tree), buildCommand=command, builds=builds)
    child = subprocess.run(["/usr/bin/node", HERE / "terminal.mjs"], input=json.dumps(request),
                           env=env, capture_output=True, text=True, timeout=75)
    if child.returncode:
        # The JS client emits stage names and status codes; keep input and wire data private.
        print(child.stderr.replace(str(root), "<trial>"), file=sys.stderr)
        raise RuntimeError("packaged terminal did not return verified output")
    result = json.loads(child.stdout)
    assert len(result["samples"]) == builds
    assert all(sample["stdout"] == "98\n" for sample in result["samples"])
    return result


def trial(args, root, rows, sidecar, arm, state, profile_path, builds):
    index, relative = state["index"], state["relative"]
    with profile(args, root, index) as (trees, env, rpc, record):
        started = now_ms()
        sock = None
        with ExitStack() as mounted:
            if arm == "native":
                CAPACITY.copy_inputs(rows, trees)
                record["native_copy_ms"] = now_ms() - started
                started = now_ms()
                record["native_fadvise_files"] = COMPILER["native_cold_hint"]((trees[index] / relative).parent)
                record["native_fadvise_ms"] = now_ms() - started
            else:
                lower, layers, sock = (root / name for name in ("lower", "layers", "stats"))
                lower.mkdir()
                layers.mkdir()
                mounted.enter_context(FIXTURE.replacement.lower_mount(
                    CAPACITY, args.mount_binary, args.archive, sidecar, lower, sock))
                record["fuse_start_ms"] = now_ms() - started
                started = now_ms()
                mounted.enter_context(CAPACITY.connect(layers, trees, lower))
                record["overlay_attach_ms"] = now_ms() - started
                target = lower / f"tree-{index:02}" / "target"
                assert COMPILER["filesystem"](lower).startswith("fuse")
                fresh, initial = WORKING_SET["scan"](args, root, target, sock, state)
                assert initial["pages"] == 0 and initial["cost"]["fuse_delta"]["bytes"] == 0
                record["initial_residency"] = initial
                if arm == "primed":
                    outcome, priming = WORKING_SET["operation"](
                        [args.study, "warm-exact", target, state["generation"], profile_path],
                        root, sock)
                    assert outcome.stderr == b""
                    record["priming"] = priming | {"requested_bytes": int(outcome.stdout)}

            fs = COMPILER["filesystem"](trees[index] / "target")
            assert fs == ("overlay" if sock else COMPILER["filesystem"](root))
            counts_before = MOUNT.telemetry(sock) if sock else None
            record["terminal"] = run_terminal(args, root, trees[index], relative, sock, rpc, env, builds)
            if sock:
                record["terminal_fuse_delta"], _ = COMPILER["counters_delta"](sock, counts_before)
                if arm == "training":
                    learned, record["learned_residency"] = WORKING_SET["scan"](args, root, target, sock, state)
                    assert record["learned_residency"]["selected_artifact_pages"] > 0
                    assert record["learned_residency"]["cost"]["fuse_delta"]["bytes"] == 0
                    profile_path.write_text(json.dumps(learned, separators=(",", ":")))
                assert not any(path.is_file() for path in layers.glob("upper-*/**/*"))
            verified = CAPACITY.verify(rows, trees, {})
    return record | dict(arm=arm, target_filesystem=fs, payload_sha256_checks=verified,
                         git_worktrees_clean=len(trees))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("t3", "inventory", "archive", "tool", "mount-binary", "study", "rustc", "scratch", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--probe", action="store_true", help="qualify PTY API and one mounted compile")
    args = parser.parse_args()
    for key, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, key, value.resolve(strict=key != "output"))
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("new output path required")

    ns = tuple(os.readlink(f"/proc/self/ns/{kind}") for kind in ("user", "mnt", "net"))
    prior = os.environ.get("ANTON_T3_TERMINAL_NS")
    if prior is None:
        env = os.environ | {"ANTON_T3_TERMINAL_NS": ",".join(ns)}
        os.execvpe("unshare", ["unshare", "-Urnm", "--propagation", "private",
                              "--", sys.executable, "-B", *sys.argv], env)
    assert all(a != b for a, b in zip(ns, prior.split(","), strict=True))
    run("ip", "link", "set", "lo", "up")
    assert run("ip", "-br", "link").split()[0] == "lo"
    assert len(run("ip", "-br", "link").splitlines()) == 1
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, LC_ALL="C")

    assert FIXTURE.replacement.sha(args.archive) == FIXTURE.replacement.BASE
    assert FIXTURE.replacement.sha(args.inventory) == FIXTURE.replacement.INVENTORY
    rows, expected, _ = FIXTURE.plan(args.inventory)
    _, _, selected, _ = COMPILER["inventory_rows"](args.inventory)
    i, relative, artifact, _ = selected
    assert len(rows) == 501 and i < GROUPS
    state = dict(index=i, relative=relative, target_artifact=Path(relative).relative_to("target").as_posix())
    record = dict(state="running", t3=run(args.t3, "--version"), kernel=os.uname().release,
                  filesystem=COMPILER["filesystem"](args.scratch), loopback_only=True,
                  measured_rpcs=["terminal.open", "terminal.attach", "terminal.write", "terminal.close"],
                  selected_artifact=dict(tree=i, path=relative, **artifact),
                  payload_files=len(rows), checkpoint_replacements=len(expected), triplets=[],
                  identities={key: CAPACITY.digest(getattr(args, key)) for key in
                              ("t3", "inventory", "archive", "tool", "mount_binary", "study", "rustc")},
                  runner_identities={name: CAPACITY.digest(HERE / name)
                                     for name in ("run.py", "consumer.py", "terminal.mjs")})

    def save():
        with tempfile.NamedTemporaryFile(dir=args.output.parent, mode="w", delete=False) as tmp:
            json.dump(record, tmp, indent=2)
            tmp.write("\n")
        Path(tmp.name).replace(args.output)

    save()
    try:
        with tempfile.TemporaryDirectory(prefix="t3c-", dir=args.scratch) as tmp:
            lab = Path(tmp)
            sidecar, setup = FIXTURE.stage_checkpoint(args, lab, rows, expected)
            record["checkpoint_preparation"] = {key: setup[key] for key in ("files", "sha256", "setup_wall_ms")}
            state["generation"] = sha256(f"{record['identities']['archive']}:{setup['sha256']}:{i}:{artifact['sha256']}".encode()).hexdigest()
            learned = lab / "working-set.json"
            root = lab / "train"
            root.mkdir()
            record["training"] = trial(args, root, rows, sidecar, "training", state, learned, 1)
            assert record["training"]["terminal"]["samples"][0]["compiler_fuse_delta"]["bytes"] > 0
            shutil.rmtree(root)
            save()
            for number, order in enumerate(() if args.probe else ORDERS, 1):
                report = dict(number=number, arms=[])
                record["triplets"].append(report)
                root = lab / f"run-{number}"
                for arm in order:
                    root.mkdir()
                    result = trial(args, root, rows, sidecar, arm, state, learned, 4)
                    report["arms"].append(result)
                    shutil.rmtree(root)
                    save()
                    sample = result["terminal"]["samples"][0]
                    print(number, arm, round(sample["command_to_marker_ms"], 2),
                          sample.get("compiler_fuse_delta"), flush=True)
                hashes = {s["executable_sha256"] for a in report["arms"] for s in a["terminal"]["samples"]}
                assert len(hashes) == 1
        record.update(state="complete", scratch_removed=not lab.exists())
        save()
    except BaseException as exc:
        record.update(state="failed", error_type=type(exc).__name__)
        save()
        raise


if __name__ == "__main__":
    main()
