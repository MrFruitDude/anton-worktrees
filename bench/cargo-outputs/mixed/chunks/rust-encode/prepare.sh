#!/bin/sh
set -eu
if [ "$#" != 2 ]; then
    echo 'usage: sh prepare.sh REPO NEW_DIRECTORY' >&2
    exit 2
fi
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir "$2"
git -C "$1" archive 7cb4828a009f708f8b9b4be3012ef321e8dc4516 crates/anton-archive | tar -x -C "$2"
crate="$2/crates/anton-archive"
cp "$here/rust_codec.rs" "$crate/src/rust_codec.rs"
python3 - "$crate" <<'PY'
from pathlib import Path
import sys
crate = Path(sys.argv[1])
manifest = crate / "Cargo.toml"
text = manifest.read_text()
before = 'zstd = "0.13.4"'
assert text.count(before) == 1
manifest.write_text(text.replace(before, 'zstandard = "=0.1.9"'))

main = crate / "src/main.rs"
text = main.read_text()
assert text.count("zstd::") == 7
main.write_text(text.replace("mod publish;", "mod publish;\nmod rust_codec;")
                    .replace("zstd::", "rust_codec::"))
PY
