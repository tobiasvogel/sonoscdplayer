/* SPDX-License-Identifier: GPL-2.0-only */
/* HD44780 16x2 character LCD on a PCF8574 I2C backpack. */
#define _POSIX_C_SOURCE 200809L  /* nanosleep */
#define HD44780_COLUMNS 16u
#define HD44780_ROWS 2u
#include "hd44780_pcf8574.h"

HD44780_BACKEND("hd44780_16x2");
