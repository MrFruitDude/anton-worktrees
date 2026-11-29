#!/bin/sh
# Copy the frozen one-hop crate and mount into a new, private build directory.
set -eu
lab=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ "$#" -ne 1 ]; then
    echo "usage: sh prepare.sh NEW_BUILD_DIRECTORY" >&2
    exit 2
fi
umask 077
mkdir -- "$1"
dest=$(CDPATH= cd -- "$1" && pwd)
mkdir "$dest/src" "$dest/mount" "$dest/mount/src"
cp "$lab/../portable/Cargo.lock" "$lab/../portable/Cargo.toml" "$dest/"
cp "$lab/../portable/src/main.rs" "$dest/src/"
cp "$lab/../mount/Cargo.lock" "$lab/../mount/Cargo.toml" "$lab/../mount/build.rs" "$dest/mount/"
cp "$lab/../mount/src/main.rs" "$dest/mount/src/"
(cd "$dest" && patch -F 0 -p1 < "$lab/two-hop.patch")
