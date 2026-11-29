"""Exercise the mount with two small generated Rust artifacts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
RUST = """
pub trait IntoBytes { fn as_bytes(&self) -> &[u8]; }
impl<const N: usize> IntoBytes for [u8; N] {
    fn as_bytes(&self) -> &[u8] { self }
}
#[used]
pub static PAYLOAD: [u8; 524288] = [91; 524288];
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packer", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=HERE/"target/release/anton-chunk-mount")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="anton-fuse-smoke-") as directory:
        scratch = Path(directory)
        source = scratch/"fixture.rs"
        source.write_text(RUST)
        compiler = os.environ.get("RUSTC", "rustc")
        relative = Path("target/debug/deps/libzerocopy-smoke.rlib")
        groups = []
        for index in range(2):
            group = scratch/"native"/f"tree-{index:02}"
            library = group/relative
            library.parent.mkdir(parents=True)
            subprocess.run([compiler,"--crate-name","zerocopy","--crate-type","rlib",
                            source,"-o",library],check=True,timeout=60)
            hash_value = hashlib.sha256(library.read_bytes()).hexdigest()
            groups.append({"root":str(group),"files":{str(relative):{
                "bytes":library.stat().st_size,"sha256":hash_value}}})
        manifest = scratch/"manifest.json"
        manifest.write_text(json.dumps({"groups":groups}))
        subprocess.run([str(args.packer.resolve(strict=True)),"pack",manifest,
                        scratch/"fixture.anton","gear","4096","12","0","true"],
                       check=True,timeout=90)
        subprocess.run(["sh",HERE/"run.sh",scratch,args.output,args.binary],
                       check=True,timeout=90)


if __name__ == "__main__":
    main()
