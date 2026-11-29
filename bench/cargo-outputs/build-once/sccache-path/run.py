"""Test private worktree OUT_DIR values through stock Cargo and local sccache."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from cache_trial import digest, output, write
from relocation import vendored_package


def test(root, cargo, wrapper=None, stats=None):
    env = {"PATH": f"{cargo.parent}:{os.environ['PATH']}", "HOME": str(root / "home"),
           "CARGO_HOME": str(root / "cargo-home"), "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_NOSYSTEM": "1", "LANG": "C", "LC_ALL": "C"}
    if wrapper:
        env.update(wrapper)
    vendored_package(root)
    source = root / "source"
    output(["git", "init", "-q", "-b", "main", source], root, env)
    write(source / "Cargo.toml", '[package]\nname="consumer"\nversion="0.1.0"\nedition="2021"\n'
          '[dependencies]\nsiteprobe="=1.0.0"\n')
    write(source / "src/main.rs", 'fn main(){println!("{}",siteprobe::site());}\n')
    output(["cargo", "generate-lockfile", "--offline"], source, env)
    output(["git", "add", "."], source, env)
    output(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
            "commit", "-qm", "fixture"], source, env)
    before = stats() if stats else None
    if before:
        assert before["compilations"] == before["cache_writes"] == 0
        assert not before["cache_hits"]["counts"] and not before["cache_misses"]["counts"]
    checkouts = []
    for name in ("a", "b"):
        tree = root / name
        output(["git", "worktree", "add", "-q", "--detach", tree, "HEAD"], source, env)
        stdout = output(["cargo", "build", "--locked", "--offline", "--message-format=json"],
                        tree, env)
        records = [json.loads(line) for line in stdout.splitlines()]
        scripts = [row for row in records if row["reason"] == "build-script-executed"]
        site_script, = [row for row in scripts if "siteprobe@1.0.0" in row["package_id"]]
        units = [{"target": row["target"]["name"], "kind": row["target"]["kind"],
                  "fresh": row["fresh"]} for row in records if row["reason"] == "compiler-artifact"]
        reported = Path(output([tree / "target/debug/consumer"], tree, env))
        expected = Path(site_script["out_dir"])
        assert expected.is_relative_to(tree / "target")
        if reported != expected:
            passed = False
        else:
            passed = (expected / "site").read_text() == str(expected)
        checkouts.append({"tree": name, "reported": str(reported).replace(str(root), "<fixture>"),
                          "expected_cargo_out_dir": str(expected).replace(str(root), "<fixture>"),
                          "passed": passed, "units": units, "stats": stats() if stats else None})
    return {"policy": "sccache" if wrapper else "stock", "initial_stats": before, "checkouts": checkouts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cargo", "sccache", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    args.cargo = args.cargo.resolve(strict=True)
    binary = args.sccache.resolve(strict=True)
    control_dir = HERE.parent / "sccache"
    prior = json.loads((control_dir / "results.json").read_text())
    assert prior["state"] == "complete" and digest(binary) == prior["binary_sha256"]
    runner = control_dir / "run.py"
    assert digest(runner) == prior["runner_sha256"]
    spec = importlib.util.spec_from_file_location("sccache_control", runner)
    control = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(control)
    cargo = control.subprocess.check_output([args.cargo, "-V"], text=True).strip()
    assert cargo == prior["cargo"]
    relocation = HERE.parent / "relocation.py"
    result = {"cargo": cargo, "sccache": prior["sccache"], "sccache_sha256": digest(binary),
              "relocation_sha256": digest(relocation), "runs": []}
    with tempfile.TemporaryDirectory(prefix="stock-", dir=HERE) as first:
        result["runs"].append(test(Path(first), args.cargo))
    with (tempfile.TemporaryDirectory(prefix="cache-", dir=HERE) as second,
          tempfile.TemporaryDirectory(prefix="scc-", dir="/tmp") as sock,
          control.private_server(Path(second), binary, sock) as (env, cli, _, startup)):
        opts = {k: env[k] for k in ("SCCACHE_DIR", "SCCACHE_SERVER_UDS")}
        opts["RUSTC_WRAPPER"] = str(binary)

        def stats():
            return json.loads(cli("--show-stats", "--stats-format", "json"))["stats"]

        result["runs"].append(test(Path(second), args.cargo, opts, stats))
    result["state"] = "complete"
    result["correct"] = all(checkout["passed"] for row in result["runs"] for checkout in row["checkouts"])
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    assert result["correct"]


if __name__ == "__main__":
    main()
