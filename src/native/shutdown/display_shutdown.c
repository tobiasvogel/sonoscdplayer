/* SPDX-License-Identifier: GPL-2.0-only */
/* Late-shutdown frame selection. Reads only the menu language; no network. */
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <string.h>
#include "display_backend.h"
#include "shutdown_frames.h" /* generated at build time from source PNGs and locales */
#include "frame_language.h"

/* The production build supplies the same header to the transport backend.
 * External/mock builds without it retain ordinary frame selection, but cannot
 * report verified transport metadata and are ineligible for managed swaps. */
#if defined(__has_include) && __has_include("display_config.h")
#include "display_config.h"
#define HAS_TRANSPORT_CONFIG 1
#endif

#if defined(HAS_TRANSPORT_CONFIG)
static int config_matches(void) {
    return strcmp(SHUTDOWN_CONFIG_CONTROLLER, SONOSCDPLAYER_DISPLAY_CONTROLLER) == 0 &&
           strcmp(SHUTDOWN_CONFIG_INTERFACE, "spi") == 0 &&
           SHUTDOWN_CONFIG_SPI_BUS == SONOSCDPLAYER_OLED_SPI_BUS &&
           SHUTDOWN_CONFIG_SPI_DEVICE == SONOSCDPLAYER_OLED_SPI_DEVICE &&
           /* The current native backends actually open /dev/spidev0.0. */
           SONOSCDPLAYER_OLED_SPI_BUS == 0u && SONOSCDPLAYER_OLED_SPI_DEVICE == 0u &&
           SHUTDOWN_CONFIG_DC_PIN == SONOSCDPLAYER_OLED_DC_PIN &&
           SHUTDOWN_CONFIG_RST_PIN == SONOSCDPLAYER_OLED_RST_PIN &&
           SHUTDOWN_CONFIG_SPI_HZ == SONOSCDPLAYER_DISPLAY_SPI_HZ;
}
#endif

static int frame_for_phase(const struct shutdown_frame_set *set, const char *phase,
                           const uint8_t **frame, size_t *size) {
    *size = SHUTDOWN_FRAME_BYTES;
    if (strcmp(phase, "transition") == 0) *frame = set->transition;
    else if (strcmp(phase, "reboot") == 0) *frame = set->reboot;
    else if (strcmp(phase, "wait") == 0) *frame = set->wait;
    else if (strcmp(phase, "final") == 0) *frame = set->final;
    /* Explicit coordinator requests only; never infer a transition from
     * language state or ordinary shutdown. This frame does not certify safety. */
    else if (strcmp(phase, "swap_wait") == 0) *frame = set->swap_wait;
    else return -1;
    return 0;
}

int main(int argc, char **argv) {
    const uint8_t *frame = NULL;
    size_t size = 0;
    const struct shutdown_frame_set *set = shutdown_frames_select(shutdown_state_dir());
    if ((argc != 2 && argc != 3) || frame_for_phase(set, argv[1], &frame, &size) != 0 ||
        (argc == 3 && strcmp(argv[2], "--dry-run") != 0)) {
        fprintf(stderr, "usage: %s transition|wait|final|reboot|swap_wait [--dry-run]\n", argv[0]);
        return 2;
    }
    const display_backend_t *backend = &shutdown_display_backend;
    if (size != backend->frame_bytes ||
        SHUTDOWN_FRAME_WIDTH != backend->width ||
        SHUTDOWN_FRAME_HEIGHT != backend->height ||
        strcmp(SHUTDOWN_FRAME_FORMAT, backend->pixel_format) != 0) {
        fprintf(stderr, "shutdown-display: frame/backend mismatch\n");
        return 1;
    }
#if defined(HAS_TRANSPORT_CONFIG)
    if (!config_matches()) {
        fprintf(stderr, "shutdown-display: frame/transport configuration mismatch\n");
        return 1;
    }
#endif
    if (argc == 3) {
        printf("phase=%s language=%s backend=%s %ux%u format=%s size=%zu", argv[1],
               set->language, backend->name, backend->width, backend->height,
               backend->pixel_format, size);
#if defined(HAS_TRANSPORT_CONFIG)
        /* RESET and color order describe build provenance; handover does not
         * reset the panel or reprogram its color-order register. */
        printf(" config_version=1 interface=spi spi_bus=%u spi_device=%u dc_pin=%u"
               " rst_pin=%u spi_hz=%u rotation=%u color_order=%s",
               SONOSCDPLAYER_OLED_SPI_BUS, SONOSCDPLAYER_OLED_SPI_DEVICE,
               SONOSCDPLAYER_OLED_DC_PIN, SONOSCDPLAYER_OLED_RST_PIN,
               SONOSCDPLAYER_DISPLAY_SPI_HZ, SHUTDOWN_CONFIG_ROTATION,
               SHUTDOWN_CONFIG_COLOR_ORDER);
#endif
        putchar('\n');
        return 0;
    }
    if (backend->show(frame, size) != 0) {
        fprintf(stderr, "shutdown-display: backend write failed\n");
        return 1;
    }
    return 0;
}
