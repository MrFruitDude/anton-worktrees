"""Qualify on-demand reads in the foreground Git refresh of packaged Linux T3."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("checkout", HERE.parents[1] / "checkout/run.py")
checkout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checkout)
ORDERS = (("stock", "rc7", "parallel"), ("parallel", "rc7", "stock"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "rc7", "parallel", "bundle", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--same-binary", action="store_true", help="Compare one research binary with read workers disabled and enabled")
    parser.add_argument("--browser", action="store_true", help="Measure synthetic thread opens after checkout verification")
    parser.add_argument("--resume", action="store_true", help="Continue a saved incomplete profile matrix")
    args = parser.parse_args()
    paths = {k: p.resolve(strict=True) for k,p in vars(args).items() if isinstance(p, Path) and k != "output"}
    args.output = args.output.resolve()
    assert args.output.exists() == args.resume
    assert checkout.output("findmnt", "-n", "-o", "FSTYPE", "-T", paths["scratch"]) == "btrfs"
    hashes = {k: checkout.sha(p) for k,p in paths.items() if k != "scratch"}
    assert hashes["t3"] == "548226aefd98858d5cac322dfbe24fdf799c5b2d3f60cf7f0c3a2fa8edf6ab51"
    assert hashes["rc7"] == "7f049ffd96d279f90ccb750d467e9d66d20f167b67bc6661befbf148a371af07"
    assert hashes["bundle"] == "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
    assert hashes["parallel"] != hashes["rc7"]
    for k in ("rc7", "parallel"):
        assert checkout.output(paths[k], "--version") == "strata-worktrees 0.2.0-rc.7"
    orders = (("off", "parallel"), ("parallel", "off")) if args.same_binary else ORDERS
    report = dict(status="RUNNING", t3=checkout.output(paths["t3"], "--version"),
                  git=checkout.output("/usr/bin/git", "--version"), kernel=os.uname().release,
                  sha256=hashes, orders=orders, profiles=[])

    if args.resume:
        prior = json.loads(args.output.read_text())
        assert prior["status"] == "RUNNING"
        assert all(prior[key] == report[key] for key in ("t3", "git", "kernel", "sha256"))
        assert prior["orders"] == [list(order) for order in orders]
        slots = [(block, pos, arm) for block, order in enumerate(orders, 1)
                 for pos, arm in enumerate(order, 1)]
        done = prior["profiles"]
        assert [(r["block"], r["position"], r["arm"]) for r in done] == slots[:len(done)]
        assert all(r.get("checkout_failure") or
                   (("browser" in r) == args.browser and len(r["creates"]) == 4) for r in done)
        report["profiles"] = done
    completed = {(r["block"], r["position"]) for r in report["profiles"]}

    def save():
        stage = args.output.with_suffix(".partial")
        stage.write_text(json.dumps(report, indent=2) + "\n")
        stage.replace(args.output)

    env_fn = checkout.make_env
    with tempfile.TemporaryDirectory(dir=paths["scratch"], prefix="anton-t3-refresh-") as folder:
        base = Path(folder)
        rpc = base / "rpc.mjs"
        rpc.write_text(checkout.NODE_RPC)
        for block, order in enumerate(orders, 1):
            for position, arm in enumerate(order, 1):
                if (block, position) in completed:
                    continue
                with tempfile.TemporaryDirectory(dir=base) as inner:
                    root = Path(inner) / "arm"
                    receipts = Path(inner) / "receipts"
                    receipts.mkdir(mode=0o700)
                    profile_env = None

                    def environment(*argv, **kwargs):
                        nonlocal profile_env
                        env = env_fn(*argv, **kwargs)
                        if arm == "parallel":
                            env["ANTON_TRIAL_RECEIPTS"] = str(receipts)
                        profile_env = env
                        return env
                    binary = paths["parallel" if arm in ("parallel", "off") else "rc7"]
                    config = SimpleNamespace(t3=paths["t3"], anton=binary, rpc_js=rpc,
                                             server_version="0.1.14-nightly.20261130.5465",
                                             startup_attempts=1200 if args.browser else 200)
                    try:
                        load = os.getloadavg()
                        with patch.object(checkout, "make_env", environment):
                            row = checkout.run_arm(config, root, {"source":paths["bundle"]}, "source",
                                                   "stock" if arm=="stock" else "anton")
                        if args.browser:
                            from browser_trial import measure
                            try:
                                row["browser"] = measure(checkout, config, root, profile_env, row, block)
                            except Exception as error:
                                # Keep checkout evidence and continue the remaining independent profiles.
                                row["browser"] = {"failure": type(error).__name__}
                                print(f"Browser failed in {block} {arm}: {error}", flush=True)
                        log = receipts / "trials.log"
                        reads = [list(map(int, line.split())) for line in log.read_text().splitlines()] if log.exists() else []
                        assert len(reads) == (3 if arm=="parallel" else 0), (arm, reads, list(receipts.iterdir()))
                        assert all(0 < n <= 6001 and 0 < size <= 114354961 for n,size in reads)
                        row.update(arm=arm, block=block, position=position, load_before=load,
                                   load_after=os.getloadavg(), refresh_helper_files_bytes=reads)
                        print(block, arm, reads, flush=True)
                    except Exception as error:
                        if not args.browser:
                            raise
                        row = dict(arm=arm, block=block, position=position, checkout_failure=type(error).__name__)
                        print(f"Qualification failed in {block} {arm}: {error}", flush=True)
                    finally:
                        if (root / "state/seeds").is_dir():
                            checkout.output(binary, "clear-seeds", env=dict(HOME=str(root/"home"),
                                    STRATA_HOME=str(root/"state"), LANG="C.UTF-8", PATH="/usr/bin:/bin"))
                    report["profiles"].append(row)
                    save()
    assert len(report["profiles"]) == sum(len(order) for order in orders)
    failures = [p for p in report["profiles"] if p.get("checkout_failure") or "failure" in p.get("browser", {})]
    report["status"] = "FINISHED_WITH_FAILURES" if failures else "COMPLETE"
    save()
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
