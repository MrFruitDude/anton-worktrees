"""Build the three-operation probe in a scratch alpha.4 checkout with relative.patch applied."""

import shutil
import subprocess
import sys
from pathlib import Path


def main():
    project = Path(sys.argv[1]).resolve()
    source = (project / "src/seed/native_mac.rs").read_text()
    guard = "flags & libc::UF_IMMUTABLE != 0,"
    assert source.count(guard) == 1 and "file.as_fd(), name, flags, now" in source
    destination = project / "src/bin/measure"
    destination.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(Path(__file__).with_name("measure.rs"), destination / "main.rs")
    expected = "(flags & libc::UF_IMMUTABLE != 0) == (super::OP.get() != Some(&super::Operation::Times)),"
    (destination / "walk.rs").write_text(
        source.replace(guard, expected).replace(
            "unsealed APFS entry:", "unexpected input flags:"
        )
    )
    subprocess.run(
        ["cargo", "build", "--locked", "--release", "--bin", "measure"],
        cwd=project,
        check=True,
    )


if __name__ == "__main__":
    main()
