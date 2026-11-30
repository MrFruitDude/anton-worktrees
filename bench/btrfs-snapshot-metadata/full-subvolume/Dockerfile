FROM debian:trixie-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends qemu-system-x86 qemu-system-data seabios btrfs-progs e2fsprogs python3 git ca-certificates && rm -rf /var/lib/apt/lists/*
