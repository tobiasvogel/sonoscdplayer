#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Stage the last shutdown stage as /run/initramfs/shutdown (run at every start
# by sonoscdplayer-power-off-hold.service; /run is emptied at every start).
#
# systemd-shutdown hands over to /run/initramfs/shutdown as PID 1 after the
# shutdown hooks. On power-off that program keeps the "safe to unplug now"
# screen until the power is unplugged; see src/native/shutdown/power_off_hold.c.
# A program staged there by someone else is left alone.
#
# Installed as /usr/local/libexec/sonoscdplayer-stage-power-off-hold.
set -eu
ROOT_PREFIX=${SONOSCDPLAYER_STAGE_ROOT:-}            # tests only
STAGE_DIR="$ROOT_PREFIX/run/initramfs"
HOLD_PROGRAM="$ROOT_PREFIX/usr/local/libexec/sonoscdplayer-power-off-hold"
STAGED_PROGRAM="$STAGE_DIR/shutdown"
OUR_MARKER="$STAGE_DIR/.sonoscdplayer-power-off-hold"

# Another service can replace shutdown without removing our marker.
# Match the bytes we staged, even after the installed binary was upgraded.
is_ours() {
    [ -f "$STAGED_PROGRAM" ] && [ ! -L "$STAGED_PROGRAM" ] || return 1
    [ -f "$OUR_MARKER" ] && [ ! -L "$OUR_MARKER" ] || return 1
    if [ ! -s "$OUR_MARKER" ]; then
        # Legacy empty marker: only trust an exact match with our installation.
        cmp -s "$HOLD_PROGRAM" "$STAGED_PROGRAM"
    else
        current=$(sha256sum < "$STAGED_PROGRAM") || return 1
        [ "$current" = "$(cat "$OUR_MARKER")" ]
    fi
}

if [ "${1:-}" = --unstage ]; then
    if is_ours; then
        rm -f "$STAGED_PROGRAM" "$OUR_MARKER"
    fi
    exit 0
fi

if [ ! -x "$HOLD_PROGRAM" ]; then
    echo "not staged: $HOLD_PROGRAM is missing" >&2
    exit 0
fi
if [ -e "$STAGED_PROGRAM" ] || [ -L "$STAGED_PROGRAM" ]; then
    if ! is_ours; then
        echo "not staged: another program is already $STAGED_PROGRAM" >&2
        exit 0
    fi
    if cmp -s "$HOLD_PROGRAM" "$STAGED_PROGRAM"; then
        if [ ! -s "$OUR_MARKER" ]; then
            sha256sum < "$STAGED_PROGRAM" > "$OUR_MARKER"
        fi
        echo "already staged: $STAGED_PROGRAM"
        exit 0
    fi
    # An older version staged by us: replaced below.
fi

mkdir -p -m 0700 "$STAGE_DIR"
# A tmpfs of our own, so the program may run even if /run is mounted noexec.
if [ -z "${SONOSCDPLAYER_STAGE_WITHOUT_MOUNT:-}" ] && ! mountpoint -q "$STAGE_DIR"; then
    kept_files=$(mktemp -d "$ROOT_PREFIX/run/sonoscdplayer-initramfs.XXXXXX")
    cp -a "$STAGE_DIR/." "$kept_files/"
    mount -t tmpfs -o mode=0700,size=8m,nosuid,nodev,exec tmpfs "$STAGE_DIR"
    cp -a "$kept_files/." "$STAGE_DIR/"
    rm -rf "$kept_files"
fi
# Mount points systemd's switch to /run/initramfs moves the old root and the
# API file systems to.
for directory in oldroot dev proc sys run; do
    mkdir -p -m 0755 "$STAGE_DIR/$directory"
done
install -m 0700 "$HOLD_PROGRAM" "$STAGED_PROGRAM"
if ! "$STAGED_PROGRAM" poweroff --dry-run >/dev/null; then
    # Never leave a program behind that cannot run: shutdown would hang.
    rm -f "$STAGED_PROGRAM" "$OUR_MARKER"
    echo "not staged: $STAGED_PROGRAM does not run here" >&2
    exit 1
fi
rm -f "$OUR_MARKER"
sha256sum < "$STAGED_PROGRAM" > "$OUR_MARKER"
echo "staged: $STAGED_PROGRAM"
