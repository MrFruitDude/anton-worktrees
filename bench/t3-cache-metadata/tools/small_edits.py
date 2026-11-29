"""Put edits close to checkout publication on a small repository and compare stock Git."""

import argparse, json, os, subprocess, tempfile, types
from pathlib import Path
from types import SimpleNamespace

from device_io import apfs


def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(old)
    return text.replace(old, new)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("runtimes", "scratch", "node", "output", "probe"):
        p.add_argument("--" + key, type=Path, required=True)
    a = p.parse_args()
    text = a.probe.read_text()
    text = once(
        text,
        "actual = command(status, check_env)",
        """actual = command(status, check_env)
            modes = {key: set(command([git, "-c", key, *status[1:]],check_env).split(b"\\0")[:-1])
                for key in ("core.trustctime=false", "core.checkstat=minimal")}""",
    )
    text = once(
        text,
        'f["alternate_detected"] = True',
        """f["alternate_detected"] = True
                f["overrides"] = {key:b" M "+os.fsencode(p) in seen for key,seen in modes.items()}""",
    )
    module = types.ModuleType("small_probe")
    exec(compile(text, str(a.probe), "exec"), module.__dict__)
    with tempfile.TemporaryDirectory(dir=a.scratch) as temp:
        root = Path(temp).resolve()
        repo = root / "source"
        repo.mkdir()
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        def git(*args):
            return subprocess.check_output(
                ["/opt/homebrew/bin/git", "-C", repo, *args], env=env
            )

        git("init", "-qb", "main")
        for name, size in zip(module.PATHS, [6018, 71209]):
            f = repo / name
            f.parent.mkdir(exist_ok=True, parents=True)
            f.write_bytes(b"a" * size)
        (repo / Path(module.PATHS[0]).parent / "untouched.ts").write_bytes(b"b" * 8192)
        for i in range(128):
            (repo / f"source-{i:03}.ts").write_bytes(b"export const v = 1;\n")
        git("add", ".")
        git(
            "-c",
            "user.name=bench",
            "-c",
            "user.email=bench@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        module.TREE = git("rev-parse", "HEAD^{tree}").decode().strip()
        out = dict(state="RUNNING", tree=module.TREE, files=131, profiles=[])
        for block, arms in enumerate(
            (
                ("stock", "control", "guarded", "retained"),
                ("retained", "guarded", "control", "stock"),
            )
        ):
            for arm in arms:
                options = SimpleNamespace(
                    t3=a.runtimes / ("control" if arm == "stock" else arm) / "t3",
                    fixture=repo,
                    node=a.node,
                    anton=None,
                )
                rows = []
                with tempfile.TemporaryDirectory(dir=a.scratch) as home:
                    base = Path(home).resolve()
                    with apfs(base, owners=True) as (mount, _, _):
                        module.run_profile(
                            options, mount, base, rows, 0 if arm == "stock" else 1
                        )
                assert (
                    all(r["cache_hit"] == (arm != "stock") for r in rows)
                    and len(rows) == 6
                )
                out["profiles"].append(dict(block=block, arm=arm, rows=rows))
                a.output.write_text(json.dumps(out, indent=2) + "\n")
                print("done", block, arm, flush=True)
        out["state"] = "COMPLETE"
        a.output.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
