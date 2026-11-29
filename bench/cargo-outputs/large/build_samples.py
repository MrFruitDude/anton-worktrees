"""Build the public benchmark dependencies with the selected Cargo toolchain."""

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("export", type=Path)
    p.add_argument("manifest", type=Path)
    p.add_argument("--scratch", type=Path, required=True)
    a = p.parse_args()
    a.export.mkdir(exist_ok=True)
    if any(a.export.iterdir()) or a.manifest.exists():
        p.error("choose an empty export directory and a fresh manifest")
    files = []
    with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
        for profile in ("debug", "release"):
            output = subprocess.check_output(
                [
                    "cargo",
                    "build",
                    "--locked",
                    "--offline",
                    "--lib",
                    *(["--release"] if profile == "release" else []),
                    "--target-dir",
                    tmp,
                    "--message-format=json",
                ],
                cwd=a.source,
                text=True,
            )
            matching = [
                row
                for line in output.splitlines()
                if (row := json.loads(line))["reason"] == "compiler-artifact"
                and row["target"]["kind"] == ["lib"]
                and row["target"]["name"] == "zerocopy"
            ]
            (row,) = matching
            folder = a.export / profile
            folder.mkdir()
            for filename in sorted(row["filenames"]):
                path = Path(filename)
                if path.suffix not in {".rlib", ".rmeta"}:
                    continue
                shutil.copyfile(path, folder / path.name)
                with path.open("rb") as library:
                    digest = hashlib.file_digest(library, "sha256").hexdigest()
                files.append(
                    {
                        "name": path.name,
                        "profile": profile,
                        "size": path.stat().st_size,
                        "sha256": digest,
                        "relative": str(Path("target") / path.relative_to(tmp)),
                    }
                )
    assert len(files) == 4
    a.manifest.write_text(
        json.dumps(
            {
                "samples": files,
                "source": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=a.source, text=True
                ).strip(),
                "cargo": subprocess.check_output(
                    ["cargo", "--version"], text=True
                ).strip(),
                "rustc": subprocess.check_output(
                    ["rustc", "--version"], text=True
                ).strip(),
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
