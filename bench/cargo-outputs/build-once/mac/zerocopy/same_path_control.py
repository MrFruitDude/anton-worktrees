"""Check output reproducibility at identical paths across stock and seeded builds."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile
import tomllib

import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]

from cache_trial_mac import SYSTEM_PATH, clone_id, digest, output, write
from zerocopy_apfs import CHECKSUM, Image
from zerocopy_trial import NAME, VERSION, build


def control(root, cargo, public_cache):
    source, tree, seed, registry, home = (root / path for path in ("source", "tree", "seed", "registry", "home"))
    env = dict(PATH=f"{cargo.parent}:{SYSTEM_PATH}", HOME=str(home), CARGO_HOME=str(registry),
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", LANG="C", LC_ALL="C")
    home.mkdir()
    shutil.copytree(public_cache, registry)

    def run(cwd, *args):
        return output(list(args), cwd, env)

    run(root, "git", "init", "-q", "-b", "main", source)
    write(source / "Cargo.toml", '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
          f'[dependencies]\n{NAME}="={VERSION}"\n')
    write(source / "src/main.rs",
          'use zerocopy::IntoBytes; fn main() { println!("{} {}", 11, [98u8,99].as_bytes()[0]); }\n')
    write(source / ".gitignore", "/target/\n")
    run(source, "cargo", "generate-lockfile", "--offline")
    lock = source / "Cargo.lock"
    assert any(row["name"] == NAME and row["checksum"] == CHECKSUM
               for row in tomllib.loads(lock.read_text())["package"])
    run(source, "git", "add", ".")
    run(source, "git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    run(source, "git", "worktree", "add", "-q", "--detach", tree, "HEAD")

    def files(library, executable=None):
        cargo_metadata = library.with_suffix(".rmeta")
        paths = dict(library=library, metadata=cargo_metadata)
        if executable is not None:
            paths["executable"] = executable
        return {k: {"sha256": digest(p), "bytes": p.stat().st_size,
                    "inode": p.stat().st_ino, "clone": clone_id(p)} for k,p in paths.items()}

    rows = []
    prepared = None
    for policy in ("stock", "stock", "seed"):
        assert not (tree / "target").exists()
        if policy == "seed":
            preparation, _ = build(source, dict(env, CARGO_BUILD_BUILD_DIR=str(seed)), "release", only=True)
            (seed_lib,) = (seed / "release/deps").glob("libzerocopy-*.rlib")
            prepared = dict(timing=preparation, artifacts=files(seed_lib))
            run(root, "/bin/cp", "-cRp", seed, tree / "target")
        build_metrics, library = build(tree, env, "release")
        assert build_metrics["dependency_fresh"] == (policy == "seed")
        executable = tree / "target/release/app"
        value = run(tree, executable)
        assert value == "11 98"
        rows.append(dict(policy=policy, build=build_metrics, artifacts=files(library, executable), output=value))
        run(tree, "cargo", "clean", "--offline")
    matches = {key: len({row["artifacts"][key]["sha256"] for row in rows}) == 1
               for key in ("library","metadata","executable")}
    return dict(matches=matches, source_commit=run(source,"git","rev-parse","HEAD"), lockfile_sha256=digest(lock),
                cargo=run(root,"cargo","-V"), seed=prepared, runs=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("cargo","public-cache","parent","output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as directory:
        image = Image(Path(directory))
        try:
            image.attach()
            result = control(image.mount, args.cargo, args.public_cache.resolve())
            args.output.write_text(json.dumps(result, indent=2) + "\n")
            print(result["matches"])
        finally:
            image.detach()
