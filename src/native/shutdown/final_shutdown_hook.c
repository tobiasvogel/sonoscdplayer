/* SPDX-License-Identifier: GPL-2.0-only */
/* Statically built systemd-shutdown hook (alternative to the shell hook).
 * systemd-shutdown runs it immediately before the actual power-off, when the
 * file systems are already unmounted or read-only: on poweroff it draws
 * "safe to unplug now". Measured on the device, the time between this frame
 * and the Raspberry Pi being off is negligible. */
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include "display_backend.h"
#include "shutdown_frames.h"
#include "frame_language.h"
#include "display_switch.h"

static const char *phase_for_action(const char *verb) {
    if (strcmp(verb, "reboot") == 0)
        return "reboot";
    if (strcmp(verb, "poweroff") == 0)
        return "safe";
    /* halt, kexec and unsupported actions must not claim poweroff. */
    return NULL;
}

int main(int argc, char **argv) {
    if ((argc != 2 && argc != 3) ||
        (argc == 3 && strcmp(argv[2], "--dry-run") != 0)) {
        fprintf(stderr, "usage: %s poweroff|reboot|halt|kexec [--dry-run]\n", argv[0]);
        return 2;
    }
    const char *phase = phase_for_action(argv[1]);
    if (argc == 3) {
        printf("action=%s phase=%s language=%s backend=%s display_switch=%d\n",
               argv[1], phase ? phase : "none",
               shutdown_frames_select(shutdown_state_dir())->language,
               shutdown_display_backend.name, shutdown_display_switch_pending());
        return 0;
    }
    /* After a display switch the old display keeps the switch instruction. */
    if (!phase || shutdown_display_switch_pending())
        return 0;
    /* The root filesystem is still mounted (read-only) at this point. */
    const struct shutdown_frame_set *set = shutdown_frames_select(shutdown_state_dir());
    const uint8_t *frame = strcmp(phase, "reboot") == 0 ? set->reboot : set->safe;
    size_t size = SHUTDOWN_FRAME_BYTES;
    if (shutdown_display_backend.width != SHUTDOWN_FRAME_WIDTH ||
        shutdown_display_backend.height != SHUTDOWN_FRAME_HEIGHT ||
        shutdown_display_backend.frame_bytes != size ||
        strcmp(shutdown_display_backend.pixel_format, SHUTDOWN_FRAME_FORMAT) != 0)
        return 1;
    /* Best effort: shutdown must proceed even when SPI/GPIO are unavailable. */
    if (shutdown_display_backend.show(frame, size) != 0) {
        fputs("shutdown-hook: OLED write unavailable\n", stderr);
    }
    return 0;
}
