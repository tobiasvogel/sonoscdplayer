/* SPDX-License-Identifier: GPL-2.0-only */
/* HD44780 character LCD on a PCF8574 I2C backpack (P0=RS, P1=RW, P2=E,
 * P3=backlight, P4..P7=D4..D7), shared by hd44780_16x2.c and hd44780_20x4.c.
 * Include it after defining HD44780_COLUMNS and HD44780_ROWS.
 *
 * A frame is 64 bytes of own characters (CGRAM: umlauts and symbols) and
 * then the character codes of all rows, as hardware/displays/hd44780.py
 * writes them. The LCD is initialized again (4-bit mode from any state), so
 * it also works if the display service never ran. The light stays on. */
#ifndef SONOSCDPLAYER_HD44780_PCF8574_H
#define SONOSCDPLAYER_HD44780_PCF8574_H
#include "../display_backend.h"
#include "display_config.h"
#include <fcntl.h>
#include <linux/i2c-dev.h>
#include <stdio.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#define HD44780_CGRAM_BYTES 64u
#define HD44780_FRAME_BYTES (HD44780_CGRAM_BYTES + HD44780_COLUMNS * HD44780_ROWS)
#define HD44780_RS 0x01u
#define HD44780_E 0x04u
#define HD44780_LIGHT 0x08u

static const uint8_t hd44780_row_addresses[4] = {0x00, 0x40, 0x14, 0x54};

static void hd44780_pause_us(long microseconds) {
    struct timespec pause = {microseconds / 1000000L, (microseconds % 1000000L) * 1000L};
    nanosleep(&pause, NULL);
}

static int hd44780_nibble(int device, uint8_t nibble, uint8_t register_select) {
    const uint8_t value = (uint8_t)(((nibble & 0x0fu) << 4) | register_select | HD44780_LIGHT);
    const uint8_t clocked[3] = {(uint8_t)(value | HD44780_E), value, value};
    return write(device, clocked, sizeof(clocked)) == (ssize_t)sizeof(clocked) ? 0 : -1;
}

static int hd44780_byte(int device, uint8_t value, uint8_t register_select) {
    if (hd44780_nibble(device, (uint8_t)(value >> 4), register_select) != 0 ||
        hd44780_nibble(device, value, register_select) != 0) return -1;
    hd44780_pause_us(register_select ? 50 : (value <= 0x03u ? 2000 : 50));
    return 0;
}

static int hd44780_show(const uint8_t *frame, size_t length) {
    if (frame == NULL || length != HD44780_FRAME_BYTES) return -1;
    char path[32];
    snprintf(path, sizeof(path), "/dev/i2c-%u", (unsigned)SONOSCDPLAYER_DISPLAY_I2C_BUS);
    const int device = open(path, O_RDWR);
    if (device < 0) {
        perror("shutdown-display: opening the I2C bus");
        return -1;
    }
    int result = ioctl(device, I2C_SLAVE, (unsigned long)SONOSCDPLAYER_DISPLAY_I2C_ADDRESS) < 0 ? -1 : 0;
    /* 8-bit state from any state, then 4-bit mode, two lines, 5x8 dots. */
    const uint8_t start[4] = {0x03, 0x03, 0x03, 0x02};
    const long start_pause[4] = {4500, 4500, 150, 150};
    for (unsigned i = 0; i < 4 && result == 0; ++i) {
        result = hd44780_nibble(device, start[i], 0);
        hd44780_pause_us(start_pause[i]);
    }
    const uint8_t setup[] = {0x28, 0x08, 0x01, 0x06, 0x40};
    for (unsigned i = 0; i < sizeof(setup) && result == 0; ++i)
        result = hd44780_byte(device, setup[i], 0);
    for (unsigned i = 0; i < HD44780_CGRAM_BYTES && result == 0; ++i)
        result = hd44780_byte(device, frame[i], HD44780_RS);
    for (unsigned row = 0; row < HD44780_ROWS && result == 0; ++row) {
        result = hd44780_byte(device, (uint8_t)(0x80u | hd44780_row_addresses[row]), 0);
        for (unsigned column = 0; column < HD44780_COLUMNS && result == 0; ++column)
            result = hd44780_byte(device,
                                  frame[HD44780_CGRAM_BYTES + row * HD44780_COLUMNS + column],
                                  HD44780_RS);
    }
    if (result == 0) result = hd44780_byte(device, 0x0c, 0);   /* display on, no cursor */
    if (result != 0) perror("shutdown-display: HD44780 transfer");
    close(device);
    return result;
}

#define HD44780_BACKEND(backend_name)                                                   \
    const display_backend_t shutdown_display_backend = {                                \
        .name = backend_name, .width = HD44780_COLUMNS, .height = HD44780_ROWS,          \
        .frame_bytes = HD44780_FRAME_BYTES, .pixel_format = "hd44780-text",              \
        .show = hd44780_show,                                                           \
    }
#endif
