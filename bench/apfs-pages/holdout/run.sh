#!/bin/bash
set -eu
: "${STAGING:?set STAGING to the disposable staging directory}"
cd "$STAGING"
export PYTHONPATH="$STAGING/apfs-multirev:$STAGING/t3bench"
exec /opt/homebrew/bin/python3 ./holdout.py --t3 "$STAGING/t3-0.1.14-nightly.20261127.5345-darwin-arm64/t3" --qualify "$STAGING/product/target/release/qualify" --product "$STAGING/product/target/release/strata-worktrees" --node /opt/homebrew/bin/node --chromedriver "$STAGING/chromedriver-mac-arm64/chromedriver" --chromium "$STAGING/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing" --scratch "$STAGING" "$@"
