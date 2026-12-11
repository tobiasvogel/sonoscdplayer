/* SPDX-License-Identifier: GPL-2.0-only */
/* After a display switch the shutdown programs are already built for the new
 * display, while the old one is still connected until the next power-off.
 * tools/display_switch.py sets this marker in /run (emptied at every start);
 * the display service then leaves the "display change" instruction on the old
 * display and these programs draw nothing. /run stays mounted until the
 * systemd-shutdown hooks run. SONOSCDPLAYER_DISPLAY_SWITCH_MARKER: tests only. */
#ifndef SONOSCDPLAYER_DISPLAY_SWITCH_H
#define SONOSCDPLAYER_DISPLAY_SWITCH_H
#include <stdlib.h>
#include <unistd.h>

#define SHUTDOWN_DISPLAY_SWITCH_MARKER "/run/sonoscdplayer-display-switch"

static inline int shutdown_display_switch_pending(void) {
    const char *path = getenv("SONOSCDPLAYER_DISPLAY_SWITCH_MARKER");
    if (path == NULL || path[0] == '\0') path = SHUTDOWN_DISPLAY_SWITCH_MARKER;
    return access(path, F_OK) == 0;
}
#endif
