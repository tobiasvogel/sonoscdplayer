/* SPDX-License-Identifier: GPL-2.0-only */
/* ST7735S 160x128 (landscape) handover: no reset; the panel keeps its setup
 * and the backlight stays as the display service left it (lit when the
 * picture is preserved at shutdown). Frames are native RGB565, 128x160
 * portrait with the rotation applied at build time. Panel offsets X=2/Y=1
 * as in hardware/displays/st7735s.py. */
#include "../display_backend.h"
#include "../transport/linux_spi_gpio.h"
#include "display_config.h"
#include <stdio.h>

#define ST7735S_FRAME_BYTES (160u * 128u * 2u)
#define ST7735S_X_OFFSET 2u
#define ST7735S_Y_OFFSET 1u

static int st7735s_show(const uint8_t *frame, size_t length) {
    if (frame == NULL || length != ST7735S_FRAME_BYTES) return -1;
    display_io_t io;
    if (display_io_open(&io, "/dev/gpiochip0", SONOSCDPLAYER_OLED_DC_PIN,
                        "/dev/spidev0.0", SONOSCDPLAYER_DISPLAY_SPI_HZ) != 0) {
        perror("shutdown-display: opening ST7735S transport");
        return -1;
    }
    /* Parameters use DC HIGH; 16-bit big-endian column and row limits. */
    const uint8_t caset = 0x2a, raset = 0x2b, ramwr = 0x2c, display_on = 0x29;
    const uint8_t columns[] = {0, ST7735S_X_OFFSET, 0, ST7735S_X_OFFSET + 127u};
    const uint8_t rows[] = {0, ST7735S_Y_OFFSET, 0, ST7735S_Y_OFFSET + 159u};
    int result = 0;
    if (display_io_write(&io, 0, &caset, 1) != 0 ||
        display_io_write(&io, 1, columns, sizeof(columns)) != 0 ||
        display_io_write(&io, 0, &raset, 1) != 0 ||
        display_io_write(&io, 1, rows, sizeof(rows)) != 0 ||
        display_io_write(&io, 0, &ramwr, 1) != 0 ||
        display_io_write(&io, 1, frame, length) != 0 ||
        display_io_write(&io, 0, &display_on, 1) != 0) {
        result = -1;
        perror("shutdown-display: ST7735S transfer");
    }
    display_io_close(&io);
    return result;
}

const display_backend_t shutdown_display_backend = {
    .name = "st7735s", .width = 160u, .height = 128u,
    .frame_bytes = ST7735S_FRAME_BYTES, .pixel_format = "rgb565",
    .show = st7735s_show,
};
