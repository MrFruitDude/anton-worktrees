"""Measure generation-aware Git refresh through packaged T3 in private profiles."""

import argparse
import importlib.util
import json
from pathlib import Path
import resource
import shlex
import tempfile
import threading
import harness_t3 as bench
import trial


def routed_shell(a, root, variant):
    wrapper = root / "probe-wrapper"

    def path(p):
        return shlex.quote(str(p))

    prefix = (
        f"export ANTON_CAPTURE_SOCKET={path(root / 'capture.sock')}\n"
        if variant == "proof" and not a.streams
        else ""
    )
    library = ""
    if variant == "proof":
        audit = path(root / "audit")
        library = (
            f"export ANTON_PROBE_LIBRARY={path(a.lib)} ANTON_PROBE_RECEIPT={path(root / 'receipt.bin')}\n"
            f'export ANTON_PROBE_AUDIT={audit}/"$kind.$$"\n'
        )
        if a.streams:
            route = path(root / "cert-path")
            library = (
                f"if test -f {route}; then IFS= read -r ANTON_PROBE_CERT < {route}; export ANTON_PROBE_CERT; fi\n"
                f"export ANTON_PROBE_LIBRARY={path(a.lib)}\n"
                f'export ANTON_PROBE_AUDIT={audit}/"$kind.$$"\n'
            )
    adapter = a.anton if a.streams else a.capture_bin
    script = f"""#!/bin/sh
case " $* " in
  *" worktree add "*)
    {prefix}exec {path(adapter)} dispatch {trial.GIT} "$@" ;;
esac
for word in "$@"; do
  case "$word" in
    status|reset|diff|diff-files|diff-index|update-index|read-tree)
      kind=$word
      {library}exec {path(a.git)} "$@" ;;
  esac
done
exec {trial.GIT} "$@"
"""
    wrapper.write_text(script)
    wrapper.chmod(0o700)
    return wrapper


def run(a):
    spec = importlib.util.spec_from_file_location("rc4_checks", a.checks)
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    assert (
        bench.sha(a.t3) == checks.SHA256["t3"]
        and bench.manifest(a.fixture_repo) == checks.FIXTURE_MANIFEST
    )
    a.path = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    if bool(a.chromium) != bool(a.chromedriver):
        raise ValueError("supply both browser and driver")
    a.messages = 80
    a.mixed, a.skip_browser, a.sample_mtime, a.repeats = False, not a.chromium, False, 4
    current = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(current[0], 1024), current[1]))
    head = bench.output(trial.GIT, "-C", a.fixture_repo, "rev-parse", "HEAD")
    arms = ("stock", "builtin", "alpha4", "matched", "proof")
    result = dict(
        status="RUNNING",
        t3_sha256=bench.sha(a.t3),
        fixture=checks.FIXTURE_TREE,
        binaries={
            key: bench.sha(getattr(a, key))
            for key in ("git", "lib", "capture_bin", "anton")
        },
        trials=[],
    )
    for order in (arms, arms[::-1]):
        for variant in order:
            a.rust = (
                a.capture_bin
                if not a.streams and variant in ("matched", "proof")
                else a.anton
            )
            route = "anton" if variant in ("alpha4", "matched", "proof") else variant
            with tempfile.TemporaryDirectory(dir=a.scratch) as folder:
                root = Path(folder).resolve()
                (root / "audit").mkdir()
                a.shell = (
                    routed_shell(a, root, variant)
                    if variant in ("matched", "proof")
                    else None
                )
                stats = {}
                captures = []
                errors = []
                broker = None
                worker = None

                def setup(repo, state, env):
                    nonlocal broker, worker
                    raw = trial.tree(repo, env)
                    seed = list(state.rglob("index.sha256"))
                    assert len(seed) == 1
                    if a.streams:
                        from certify import certify

                        (cert, entries), cost = trial.measured(
                            lambda: certify(seed[0].parent / "tree", raw)
                        )
                        (root / "cert-path").write_text(str(cert) + "\n")
                        stats.update(**entries, validation=cost)
                        return
                    allow, cost = trial.measured(
                        lambda: trial.verify_seed(seed[0].parent / "tree", raw)
                    )
                    stats.update(eligible_files=len(allow), validation=cost)
                    broker = trial.Broker(root, allow, checks.FIXTURE_TREE.encode())
                    broker.socket.settimeout(90)

                    def handle():
                        try:
                            for _ in range(3):
                                broker.capture()
                                captures.append(broker.elapsed)
                        except BaseException as e:
                            errors.append(str(e))

                    worker = threading.Thread(target=handle, daemon=True)
                    worker.start()

                a.after_warm = setup if variant == "proof" else None
                try:
                    row = bench.trial(a, root, route, None)
                    try:
                        checks.validate(row, route, head)
                    except AssertionError:
                        print(
                            "failed arm",
                            variant,
                            [
                                (
                                    x["cache_entries"],
                                    x["seed_hits"],
                                    x["observed_cache_hit"],
                                )
                                for x in row["creates"]
                            ],
                            flush=True,
                        )
                        raise
                    row["edit_control"] = checks.check_edit(trial.GIT, root, a.path)
                    if worker:
                        worker.join(5)
                        assert not worker.is_alive() and not errors, errors
                        assert len(captures) == 3
                finally:
                    if broker:
                        broker.close()
                audits = {}
                for f in (root / "audit").iterdir():
                    kind = f.name.split(".")[0]
                    calls, hits = map(int, f.read_text().split())
                    audits.setdefault(kind, []).append(
                        dict(comparisons=calls, hits=hits)
                    )
                if variant == "proof" and a.streams:
                    assert (
                        sum(
                            entry["hits"] >= 5900
                            for entry in audits.get("update-index", [])
                        )
                        >= 3
                    ), audits
                row.update(
                    variant=variant,
                    receipt_setup=stats,
                    capture_ms=captures,
                    git_processes=audits,
                )
            result["trials"].append(row)
            a.output.write_text(json.dumps(result, indent=2) + "\n")
            print(variant, len(row["creates"]), audits, flush=True)
    result["status"] = "COMPLETE"
    a.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in (
        "t3",
        "checks",
        "scratch",
        "fixture-repo",
        "git",
        "capture-bin",
        "lib",
        "anton",
        "output",
        "node",
    ):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--streams", action="store_true")
    p.add_argument("--chromium")
    p.add_argument("--chromedriver")
    p.add_argument("--rounds", type=int, default=16)
    run(p.parse_args())
