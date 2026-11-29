#!/bin/sh
set -eu
if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
  echo "Usage: sh run.sh FIXTURE OUTPUT [MOUNT_BINARY]" >&2
  exit 2
fi
dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
fixture=$(realpath "$1")
out=$(realpath -m "$2")
binary=$(realpath "${3:-$dir/target/release/anton-chunk-mount}")
mkdir -p "$out"
unshare -Urnm -- python3 -B "$dir/check.py" \
 --binary "$binary" --fixture "$fixture" \
 --output "$out/baseline-ablation.json" --log "$out/baseline-ablation-fuse.log"
unshare -Urnm -- python3 -B "$dir/check.py" --no-open \
 --binary "$binary" --fixture "$fixture" \
 --output "$out/no-open-ablation.json" --log "$out/no-open-ablation-fuse.log"
