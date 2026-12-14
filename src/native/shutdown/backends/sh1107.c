/* SPDX-License-Identifier: GPL-2.0-only */
/* SH1107 128x64 (landscape) handover: no reset; the panel keeps its setup
 * from the display service. Frames are native bytes: 16 pages of 64 columns,
 * rotation already applied at build time (tools/build_shutdown_renderer.py). */
#include "../display_backend.h"
#include "../transport/linux_spi_gpio.h"
#include "display_config.h"
#include <stdio.h>

#define SH1107_PAGES 16u
#define SH1107_PAGE_BYTES 64u

static int sh1107_show(const uint8_t *frame, size_t length) {
    if (frame == NULL || length != SH1107_PAGES * SH1107_PAGE_BYTES) return -1;
    display_io_t io;
    if (display_io_open(&io, "/dev/gpiochip0", SONOSCDPLAYER_OLED_DC_PIN,
                        "/dev/spidev0.0", SONOSCDPLAYER_DISPLAY_SPI_HZ) != 0) {
        perror("shutdown-display: opening SH1107 transport");
        return -1;
    }
    int result = 0;
    /* SH1107 command parameters use DC LOW, like the commands themselves. */
    for (unsigned page = 0; page < SH1107_PAGES && result == 0; ++page) {
        const uint8_t address[] = {(uint8_t)(0xb0u | page), 0x00, 0x10};
        if (display_io_write(&io, 0, address, sizeof(address)) != 0 ||
            display_io_write(&io, 1, frame + page * SH1107_PAGE_BYTES, SH1107_PAGE_BYTES) != 0)
            result = -1;
    }
    const uint8_t on = 0xaf;
    if (result == 0 && display_io_write(&io, 0, &on, 1) != 0)
        result = -1;
    if (result != 0)
        perror("shutdown-display: SH1107 transfer");
    display_io_close(&io);
    return result;
}

const display_backend_t shutdown_display_backend = {
    .name = "sh1107", .width = 128u, .height = 64u,
    .frame_bytes = SH1107_PAGES * SH1107_PAGE_BYTES, .pixel_format = "mono1-vlsb",
    .show = sh1107_show,
};
