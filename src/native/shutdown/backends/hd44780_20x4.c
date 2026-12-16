/* SPDX-License-Identifier: GPL-2.0-only */
/* HD44780 20x4 character LCD on a PCF8574 I2C backpack. */
#define _POSIX_C_SOURCE 200809L  /* nanosleep */
#define HD44780_COLUMNS 20u
#define HD44780_ROWS 4u
#include "hd44780_pcf8574.h"

HD44780_BACKEND("hd44780_20x4");
