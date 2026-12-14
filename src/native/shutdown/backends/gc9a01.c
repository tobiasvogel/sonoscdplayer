/* SPDX-License-Identifier: GPL-2.0-only */
/* GC9A01 240x240 (round) handover: no reset; the panel keeps its setup and
 * the backlight stays as the display service left it (lit when the picture
 * is preserved at shutdown). Frames are native RGB565, 240x240, with the
 * rotation applied at build time. No panel offsets (see
 * hardware/displays/gc9a01.py). */
#include "../display_backend.h"
#include "../transport/linux_spi_gpio.h"
#include "display_config.h"
#include <stdio.h>

#define GC9A01_SIDE 240u
#define GC9A01_FRAME_BYTES (GC9A01_SIDE * GC9A01_SIDE * 2u)

static int gc9a01_show(const uint8_t *frame, size_t length) {
    if (frame == NULL || length != GC9A01_FRAME_BYTES) return -1;
    display_io_t io;
    if (display_io_open(&io, "/dev/gpiochip0", SONOSCDPLAYER_OLED_DC_PIN,
                        "/dev/spidev0.0", SONOSCDPLAYER_DISPLAY_SPI_HZ) != 0) {
        perror("shutdown-display: opening GC9A01 transport");
        return -1;
    }
    /* Parameters use DC HIGH; 16-bit big-endian column and row limits. */
    const uint8_t column_address = 0x2a, row_address = 0x2b;
    const uint8_t memory_write = 0x2c, display_on = 0x29;
    const uint8_t limits[] = {0, 0, 0, GC9A01_SIDE - 1u};
    int result = 0;
    if (display_io_write(&io, 0, &column_address, 1) != 0 ||
        display_io_write(&io, 1, limits, sizeof(limits)) != 0 ||
        display_io_write(&io, 0, &row_address, 1) != 0 ||
        display_io_write(&io, 1, limits, sizeof(limits)) != 0 ||
        display_io_write(&io, 0, &memory_write, 1) != 0 ||
        display_io_write(&io, 1, frame, length) != 0 ||
        display_io_write(&io, 0, &display_on, 1) != 0) {
        result = -1;
        perror("shutdown-display: GC9A01 transfer");
    }
    display_io_close(&io);
    return result;
}

const display_backend_t shutdown_display_backend = {
    .name = "gc9a01", .width = GC9A01_SIDE, .height = GC9A01_SIDE,
    .frame_bytes = GC9A01_FRAME_BYTES, .pixel_format = "rgb565",
    .show = gc9a01_show,
};
