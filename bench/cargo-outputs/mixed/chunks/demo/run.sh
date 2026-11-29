#!/bin/sh
set -eu
if [ "$#" -ne 0 ]; then
    echo 'Usage: sh run.sh' >&2
    exit 2
fi
demo=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
chunks=$(dirname "$demo")
for command in cargo rustc git patch python3 unshare mount umount readlink; do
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
if test -n "${ANTON_CHECKPOINT_BIN:-}"; then
    kit=$(CDPATH= cd -- "$ANTON_CHECKPOINT_BIN" && pwd)
else
    repo=$(CDPATH= cd -- "$chunks/../../../.." && pwd)
    cargo install --locked --path "$repo/crates/anton-checkpoint-tools" --root "$scratch/kit"
    kit="$scratch/kit/bin"
fi
ln -s "$kit/anton-checkpoint" "$scratch/bin/checkpoint"
ln -s "$kit/anton-checkpoint-mount" "$scratch/bin/mount-checkpoint"
ln -s "$kit/anton-working-set-study" "$scratch/bin/working-set"

origin_ns=$(readlink /proc/self/ns/mnt)
python3 -B "$demo/demo.py" --prepare "$scratch/runtime" "$scratch/bin"
unshare -Urnm -- python3 -B "$demo/demo.py" "$scratch/runtime" "$scratch/bin" "$origin_ns"
