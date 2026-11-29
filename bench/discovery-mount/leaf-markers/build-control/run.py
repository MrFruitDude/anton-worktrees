"""Observe native Make after stock and cached packaged T3 worktree creation."""
import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import tempfile
import time


def fixture(git, root, output, env):
    repo = root / "fixture"
    output(git, "init", "-q", "-b", "main", repo, env=env)
    (repo / "Makefile").write_text("$(APP): main.c\n\t$(CC) $< -o $@\n")
    revisions = {}
    for revision in ("A", "B"):
        (repo / "main.c").write_text(
            f'#include <stdio.h>\nint main(void) {{ puts("{revision}"); }}\n'
        )
        output(git, "-C", repo, "add", "Makefile", "main.c", env=env)
        output(git, "-C", repo, "-c", "user.name=Fixture",
               "-c", "user.email=fixture@example.invalid", "commit", "-qm", revision, env=env)
        revisions[revision] = output(git, "-C", repo, "rev-parse", "HEAD", env=env)
        if revision == "A":
            output(git, "-C", repo, "branch", "revision-a", env=env)
    return repo, revisions


def probe(args, bench, root, git, revisions, arm):
    before = bench.output
    creates, control = [], {}
    shared = root / "shared-app"
    old_checkout = root / "revision-a"

    def intercept(*command, **kwargs):
        request = kwargs.get("input", "")
        if not request or '"vcs.createWorktree"' not in request:
            return before(*command, **kwargs)
        env = kwargs["env"]

        def make(worktree, *switches):
            return before("/usr/bin/make", "-s", *switches, "-C", worktree, f"APP={shared}", env=env)

        if creates:
            payload = json.loads(request)["payload"]
            repo = Path(payload["cwd"])
            home = Path(env["T3CODE_HOME"])
            if arm == "anton":
                donors = list((Path(env["STRATA_HOME"]) / "seeds").rglob("tree/main.c"))
            elif arm == "builtin":
                donors = list((home / "caches/worktree-checkouts").glob("*/*/files/main.c"))
            else:
                donors = []
            assert len(donors) == int(arm != "stock")
            donor_mtime = donors[0].stat().st_mtime_ns if donors else None
            ready = time.time_ns()
            time.sleep(2.1)
            before(git, "-C", repo, "worktree", "add", "-q", "--detach",
                   old_checkout, "origin/revision-a", env=env)
            assert before(git, "-C", old_checkout, "rev-parse", "HEAD", env=env) == revisions["A"]
            make(old_checkout)
            assert before(shared, env=env) == "A"
            old_hash = bench.sha(shared)
            old_time = shared.stat().st_mtime_ns
            assert ready < old_time and (donor_mtime is None or donor_mtime < old_time)

            if args.target_age:
                deadline = old_time + round(args.target_age * 1e9)
                time.sleep(max(0, (deadline - time.time_ns()) / 1e9))

        started = time.time_ns()
        if creates:
            assert started - old_time >= round(args.target_age * 1e9)
        response = before(*command, **kwargs)
        returned = time.time_ns()
        worktree = Path(json.loads(response)["value"]["worktree"]["path"]).resolve()
        creates.append(worktree)
        if len(creates) == 2:
            source = worktree / "main.c"
            mtime = source.stat().st_mtime_ns
            make(worktree)
            result = before(shared, env=env)
            final_hash, final_time = bench.sha(shared), shared.stat().st_mtime_ns
            assert result in ("A", "B")
            assert (final_hash == old_hash) == (result == "A")
            assert (final_time == old_time) == (result == "A")
            make(worktree, "-B")
            assert before(shared, env=env) == "B"
            assert source.stat().st_mtime_ns == mtime
            control.update(cache_observed_ns=ready, cache_source_mtime_ns=donor_mtime,
                           revision_a_binary_mtime_ns=old_time,
                           worktree_create_started_ns=started, worktree_create_returned_ns=returned,
                           revision_b_source_mtime_ns=mtime, output_mtime_after_make_ns=final_time,
                           output_before_make="A", output_after_default_make=result, output_after_forced_make="B",
                           binary_reused=(final_hash == old_hash),
                           binary_sha256_before_make=old_hash, binary_sha256_after_make=final_hash)
        return response

    bench.output = intercept
    try:
        row = bench.trial(args, root, arm, None)
    finally:
        bench.output = before
    cold, warm = row["creates"]
    assert row["regular_files"] == 2 and row["head"] == revisions["B"]
    assert row["readback_setting"] is (arm == "builtin")
    assert not cold["cache_published_before"] and warm["cache_published_before"] is (arm != "stock")
    assert cold["checksum"] == warm["checksum"] == row["fixture_sha256"]
    assert cold["status"] == warm["status"] == ""
    payload_shares = warm["storage"]["cache_payload_shared_by_checkout"][1]
    assert payload_shares == (2 if arm != "stock" else 0)
    assert warm["seed_hits"] == int(arm == "anton")
    assert control
    control.update(cache_hit=(arm != "stock"), anton_seed_hits=warm["seed_hits"],
                   shared_payload_files=payload_shares, git_status=warm["status"],
                   checkout_manifest_sha256=warm["checksum"], revision_b_tree=row["fixture_tree"])
    return control


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("scratch", "t3", "t3-archive", "anton", "holdout-runner", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--target-age", type=float, default=0)
    parser.add_argument("--node", default="/opt/homebrew/bin/node")
    parser.add_argument("--path", default="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    args = parser.parse_args()
    assert args.target_age >= 0
    holdout = runpy.run_path(str(args.holdout_runner))
    bench = holdout["bench"]
    git = shutil.which("git", path=args.path)
    assert bench.MAC and git
    output = bench.output
    root_device = output("/bin/df", "-P", args.scratch).splitlines()[-1].split()[0]
    assert "APFS" in output("/usr/sbin/diskutil", "info", root_device)
    sums = {name: bench.sha(getattr(args, name)) for name in ("t3", "t3_archive", "anton")}
    assert all(sums[name] == holdout["SHA256"][name] for name in ("t3", "t3_archive"))
    assert output(args.anton, "--version") == "strata-worktrees 0.2.0-rc.5"
    args.rust, args.repeats = args.anton, 2
    args.mixed, args.skip_browser, args.sample_mtime = False, True, False
    orders = (("stock", "builtin", "anton"), ("anton", "builtin", "stock"))
    result = dict(status="RUNNING", minimum_target_age_s=args.target_age, orders=orders, filesystem="APFS", trials=[], sha256=sums,
                  anton_commit=holdout["ANTON_COMMIT"], t3_commit=holdout["T3_COMMIT"],
                  t3=output(args.t3, "--version"), git=output(git, "--version"),
                  make=output("/usr/bin/make", "--version").splitlines()[0],
                  cc=output("/usr/bin/cc", "--version").splitlines()[0],
                  model=output("/usr/sbin/sysctl", "-n", "hw.model"),
                  macos=output("/usr/bin/sw_vers", "-productVersion"))

    def save():
        temporary = args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, indent=2) + "\n")
        temporary.replace(args.output)

    save()
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="make-fixture-") as tmp:
        base = Path(tmp).resolve()
        args.fixture_repo, revisions = fixture(git, base, output, dict(
            PATH=args.path, HOME=str(base), LANG="C", GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z"))
        result["revisions"] = revisions
        for block, order in enumerate(orders, 1):
            for arm in order:
                with tempfile.TemporaryDirectory(dir=args.scratch, prefix=f"make-{arm}-") as folder:
                    row = probe(args, bench, Path(folder).resolve(), git, revisions, arm)
                row.update(block=block, arm=arm)
                result["trials"].append(row)
                save()
                print(block, arm, row["output_after_default_make"], flush=True)
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
