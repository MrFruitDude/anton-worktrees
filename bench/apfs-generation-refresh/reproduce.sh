#!/bin/sh
# Run the Mac studies in disposable fixtures with explicit binaries and evidence paths.
set -eu
if [ "$#" -ne 3 ]; then
    echo "usage: sh reproduce.sh pinned|original-stream|volume-bound cli|rpc|device NEW-RESULT.json" >&2
    exit 2
fi
variant=$1
workload=$2
output=$3
case "$variant" in pinned|original-stream|volume-bound) ;; *) exit 2 ;; esac
study=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
bench=$(dirname -- "$study")
: "${SCRATCH:?Set SCRATCH to an existing private scratch directory}"
: "${ANTON:?Set ANTON to the downloaded Apple Silicon alpha.4 executable}"
: "${PROBE_GIT:?Set PROBE_GIT to the Git binary built with patch_git.py}"
: "${PROBE_LIBRARY:?Set PROBE_LIBRARY to the chosen Rust dylib}"
set -- --scratch "$SCRATCH" --git "$PROBE_GIT" --lib "$PROBE_LIBRARY" --anton "$ANTON" --output "$output"
if [ "$variant" = pinned ]; then
    : "${CAPTURE_BIN:?Supply the pinned experiment build of Anton}"
    set -- "$@" --capture-bin "$CAPTURE_BIN"
else
    set -- "$@" --streams --capture-bin "$ANTON"
fi
# Keep the selected receipt implementation first in Python's module search path.
export PYTHONPATH="$study/$variant:$study:$bench/packed-refs:$bench"
case "$workload" in
    cli)
        exec python3 -B "$study/trial.py" "$@" --fixture "${FIXTURE:?Set FIXTURE to the pinned public source repository}" --blocks 8
        ;;
    rpc)
        : "${T3:?Set T3 to the packaged .5413 executable}"
        : "${FIXTURE:?Set FIXTURE to the pinned public source repository}"
        harness=$(mktemp -d "$SCRATCH/rpc-harness.XXXXXXXX")
        trap 'rm -f "$harness/harness_t3.py"; rmdir "$harness"' EXIT
        cp "$bench/t3_builtin_cache.py" "$harness/harness_t3.py"
        python3 -B "$study/patch_harness.py" "$harness/harness_t3.py"
        export PYTHONPATH="$harness:$PYTHONPATH"
        if [ -n "${CHROMIUM:-}" ] || [ -n "${CHROMEDRIVER:-}" ]; then
            set -- "$@" --chromium "${CHROMIUM:?}" --chromedriver "${CHROMEDRIVER:?}"
        fi
        python3 -B "$study/rpc.py" "$@" --fixture-repo "$FIXTURE" --t3 "$T3" \
            --checks "$bench/results/checkout-macos-rc4-5413/run.py" --node "${NODE:-/opt/homebrew/bin/node}"
        ;;
    device) exec python3 -B "$study/device.py" "$@" ;;
    *) exit 2 ;;
esac
