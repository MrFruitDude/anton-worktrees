"""Compare supported close cost and verify non-idle fallback against the refined CLI."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
idle = runpy.run_path(str(HERE / "verify.py"))
run, digest, fixture = idle["run"], idle["digest"], idle["fixture"]


def copy_up(args, root, store, layers, relative, expected_over, *, sparse=False):
    target = root / "target"
    target.mkdir(exist_ok=True)
    label = store.name + "-write"
    with idle["view"](root, args.mount, ["--generation", store / "current"], label) as lower, ExitStack() as stack:
        fixture["overlay"](stack, layers, target, lower, 0)
        assert digest(target / relative) == expected_over
        with (target / relative).open("r+b") as file:
            first = file.read(1)[0]
            file.seek(0)
            file.write(bytes([first ^ 1]))
            if sparse:
                file.truncate(8 << 20)
            file.flush()
            os.fsync(file.fileno())
        return digest(target / relative)


def trial(args):
    root = args.work
    archive = root / "base.anton"
    prior, trees, inherited, inherited_sha = idle["prepare"](root, archive, args.writer, args.baseline)
    inherited = inherited.relative_to("target")
    record = archive, prior, trees
    selected = next(row for row in (json.loads(line) for line in run(args.writer, "list", archive).splitlines())
                    if row["path"].startswith("tree-00/target/") and 65_536 <= row["bytes"] <= 500_000
                    and Path(row["path"]).relative_to("tree-00/target") != inherited)
    relative = Path(selected["path"]).relative_to("tree-00/target")
    cli_compatible = False
    samples = []
    for pair in range(args.pairs):
        arms = [("ordinary", args.baseline), ("refined", args.refined)]
        for arm, binary in (arms if pair % 2 == 0 else reversed(arms)):
            store, layers, _ = idle["bootstrap"](root, record, binary, name=f"{arm}-{pair}")
            expected = copy_up(args, root, store, layers, relative, selected["sha256"])
            assert expected != selected["sha256"]
            if not cli_compatible:
                files = [root / name for name in ("ordinary-auto", "refined-auto")]
                old, new = [json.loads(run(bin_, "pack-auto", archive, layers, output))
                            for bin_, output in zip((args.baseline, args.refined), files)]
                assert old.keys() == new.keys() and old["files"] == new["files"] == 1
                assert all(old[key] == new[key] for key in old.keys() - {"pack_s"})
                assert digest(files[0]) == digest(files[1])
                cli_compatible = True
            idle["cache"](archive, cold=False)
            row = idle["measure"](binary, store)
            assert row["outcome"] == "checkpointed" and not row["fast"], row
            assert (store / "current").readlink() != Path("first")
            saved = json.loads((store / "current/reopen.json").read_text())
            assert bool(saved.get("idle_proof")) == (arm == "refined")
            with idle["view"](root, args.mount, ["--generation", store / "current"], f"{arm}-{pair}-reopen") as lower:
                assert digest(lower / "tree-00/target" / relative) == expected
                assert digest(lower / "tree-00/target" / inherited) == inherited_sha
            idle_again = idle["measure"](binary, store)
            assert idle_again["outcome"] == "unchanged" and idle_again["fast"] == (arm == "refined"), idle_again
            samples.append(row | dict(pair=pair, arm=arm, subsequent_idle_fast=idle_again["fast"]))

    store, layers, _ = idle["bootstrap"](root, record, args.refined, name="sparse")
    sparse_digest = copy_up(args, root, store, layers, relative, selected["sha256"], sparse=True)
    old = layers / "upper-00" / relative
    assert old.stat().st_blocks * 512 < old.stat().st_size
    result = json.loads(run(args.refined, "advance", store))
    assert result["outcome"] == "retained" and "sparse" in result["capture"]["reason"].lower(), result["capture"]
    assert (store / "current").readlink() == Path("first") and digest(old) == sparse_digest
    return dict(samples=samples, pack_auto_json_and_bytes_match=True,
                supported_copyups_reopened=True, sparse_retained=True,
                sparse_reason=result["capture"]["reason"], archive_bytes=archive.stat().st_size,
                edited_file_bytes=selected["bytes"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "refined", "mount", "writer", "archive", "scratch", "output"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    if args.work:
        print(json.dumps(trial(args)))
        return
    assert not args.output.exists() and digest(args.archive) == idle["ARCHIVE"]
    with tempfile.TemporaryDirectory(prefix="edited-advance-", dir=args.scratch) as temporary:
        root = Path(temporary)
        shutil.copyfile(args.archive, root / "base.anton")
        with (root / "base.anton").open("rb") as file:
            os.fsync(file.fileno())
        report = json.loads(run("unshare", "-Urnm", "--propagation", "private", "--",
                               sys.executable, "-B", __file__, *sys.argv[1:], "--work", root))
    report.update(state="complete", runner_sha256=digest(Path(__file__)), scratch_removed=not root.exists(),
                  binaries={name: digest(getattr(args, name)) for name in ("baseline", "refined", "mount", "writer")})
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
