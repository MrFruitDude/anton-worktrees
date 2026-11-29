"""Capture the compiler-artifact manifest identity for the seed command."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from zerocopy_trial import NAME, VERSION, measure, output, registry_files, write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("cargo", "registry", "lock", "parent", "output"):
        parser.add_argument("--" + arg, required=True, type=Path)
    a = parser.parse_args()
    cargo = a.cargo.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=a.parent, prefix="seed-manifest-") as name:
        tmp = Path(name)
        reg = tmp / "registry"
        src = tmp / "source"
        lock = tomllib.loads(a.lock.read_text())
        registry_files(a.registry, reg, lock)
        write(src/"Cargo.toml", '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
              f'[dependencies]\n{NAME}="={VERSION}"\n')
        write(src/"src/main.rs",
              'use zerocopy::IntoBytes; fn main() { println!("{} {}", 11, [98u8,99].as_bytes()[0]); }\n')
        env = dict(PATH=f'{cargo.parent}:{os.environ["PATH"]}', HOME=str(tmp/'home'),
                   CARGO_HOME=str(reg), CARGO_BUILD_BUILD_DIR=str(tmp/'seed'),
                   LC_ALL='C', LANG='C')
        output(["cargo", "generate-lockfile", "--offline"], src, env)
        generated = tomllib.loads((src/"Cargo.lock").read_text())
        package, = (p for p in generated["package"] if p["name"] == NAME)
        reference, = (p for p in lock["package"] if p["name"] == NAME and p["version"] == VERSION)
        assert all(package[key] == reference[key] for key in ("name", "version", "source", "checksum"))
        args = ["cargo", "build", "--offline", "--locked", "--message-format=json", "-p", NAME, "--release"]
        _, emitted = measure(args, src, env)
        units = []
        for line in emitted.splitlines():
            event = json.loads(line)
            if event["reason"] != "compiler-artifact":
                continue
            manifest = Path(event["manifest_path"]).resolve(strict=True).relative_to(reg)
            assert manifest.parts[:2] == ("registry", "src")
            assert manifest.parts[-2:] == (f"{NAME}-{VERSION}", "Cargo.toml")
            assert event["package_id"].endswith(f"#{NAME}@{VERSION}")
            units.append(dict(package_id=event["package_id"], manifest=str(manifest),
                              kind=event["target"]["kind"], name=event["target"]["name"],
                              fresh=event["fresh"]))
        assert {(unit["name"], tuple(unit["kind"])) for unit in units} == {
            (NAME, ("lib",)), ("build-script-build", ("custom-build",)),
        }
        a.output.write_text(json.dumps(dict(args=args, package=package, units=units), indent=2)+"\n")


if __name__ == "__main__":
    main()
