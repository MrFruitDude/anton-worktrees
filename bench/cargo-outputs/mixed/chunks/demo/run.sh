#!/bin/sh
set -eu
if [ "$#" -ne 0 ]; then
    echo 'Usage: sh run.sh' >&2
    exit 2
fi
demo=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
chunks=$(dirname "$demo")
for command in cargo git patch python3 unshare mount umount readlink; do
    command -v "$command" >/dev/null || { echo "Required: $command" >&2; exit 1; }
done
test -c /dev/fuse || { echo 'Required: /dev/fuse' >&2; exit 1; }

scratch=$(mktemp -d "${TMPDIR:-/var/tmp}/anton-checkpoint-demo.XXXXXXXX")
trap 'rm -r -- "$scratch"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir "$scratch/bin" "$scratch/runtime" "$scratch/tmp"
export CARGO_TARGET_DIR="$scratch/target" TMPDIR="$scratch/tmp"

sh "$chunks/two-hop/prepare.sh" "$scratch/two-hop"
cargo build --release --locked --manifest-path "$scratch/two-hop/Cargo.toml"
cp "$CARGO_TARGET_DIR/release/anton-chunk-study" "$scratch/bin/pack-base"
cargo build --release --locked --manifest-path "$scratch/two-hop/mount/Cargo.toml"
cp "$CARGO_TARGET_DIR/release/anton-chunk-mount" "$scratch/bin/mount-base"
cargo build --release --locked --manifest-path "$chunks/upper-checkpoint/Cargo.toml"
cp "$CARGO_TARGET_DIR/release/anton-chunk-study" "$scratch/bin/checkpoint"
cp "$CARGO_TARGET_DIR/release/anton-checkpoint-mount" "$scratch/bin/mount-checkpoint"

origin_ns=$(readlink /proc/self/ns/mnt)
unshare -Urnm -- python3 -B "$demo/demo.py" "$scratch/runtime" "$scratch/bin" "$origin_ns"
