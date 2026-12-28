#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Build the last shutdown stage (src/native/shutdown/power_off_hold.c) as a
# static program. Build only: never installs, stages or shuts down.
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
BUILD_DIR="${BUILD_DIR:-$ROOT/build/power-off-hold}"
CC="${CC:-cc}"
mkdir -p "$BUILD_DIR"
"$CC" -std=c11 -O2 -Wall -Wextra -Werror -static \
    "$ROOT/src/native/shutdown/power_off_hold.c" \
    -o "$BUILD_DIR/sonoscdplayer-power-off-hold"
chmod 0755 "$BUILD_DIR/sonoscdplayer-power-off-hold"
for verb in poweroff reboot halt kexec; do
    "$BUILD_DIR/sonoscdplayer-power-off-hold" "$verb" --dry-run
done
