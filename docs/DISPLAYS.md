# Displays

The player uses one display at a time. SSD1327, SSD1351, SH1107, ST7735S,
GC9A01 and the HD44780 character LCDs (16x2, 20x4) are connected to the live
player, including menus and shutdown screens; the firmware boot splash exists
for SSD1327, SSD1351 and SH1107. Choose
the controller through `[display]` in `player.toml`; see
[Display configuration](DISPLAY_CONFIGURATION.md). Other entries remain
standalone diagnostics or evaluated hardware as noted below.

| Module | Controller | Size | Interface | State |
|---|---|---|---|---|
| OLED, 128×128 grayscale | SSD1327 | 128×128 | SPI | In use by the player |
| Waveshare 1.5" RGB OLED Module, SKU 14747 | SSD1351 | 128×128, color | SPI | Live player, menu, notices and colored startup/shutdown logo confirmed on hardware. See [SSD1351](SSD1351.md) |
| Waveshare 1.3" OLED Module (C), SKU 18179 | SH1107 | 128×64 (landscape) | SPI, I2C | Live player over SPI with boot splash and shutdown screens (to be confirmed on hardware); I2C diagnostic only. See [SH1107](SH1107.md) |
| Waveshare 1.8" LCD Module, SKU 13892 | ST7735S | 160×128 (landscape), color | SPI | Live player (to be confirmed on hardware); driver confirmed (RGB, rotation 270); dimmable backlight; shutdown screens; no firmware boot splash yet. See [ST7735S](ST7735S.md) |
| Waveshare 1.28" round LCD Module, SKU 19192 | GC9A01 | 240×240, round, color | SPI | Live player with its own round layout (to be confirmed on hardware); dimmable backlight; shutdown screens; no firmware boot splash. See [GC9A01](GC9A01.md) |
| Character LCD 16×2 or 20×4 with PCF8574 I2C backpack | HD44780 | 16×2 or 20×4 characters | I2C | Live player as text (to be confirmed on hardware); umlauts and symbols from the LCD's own character memory; shutdown texts; no boot splash. See [HD44780](HD44780.md) |
| Waveshare 1.54" e-Paper Module (G), SKU 30475 | – | 200×200, four colors | SPI | **Evaluated, not suitable** |

## Evaluated and not suitable

**Waveshare 1.54" four-color e-Paper Module (G), SKU 30475.** The module works,
but it has no partial refresh and a full image takes about 20 seconds. That is
too slow for track and status changes and for navigating the menus. No driver
or profile for it is included.

## Choosing pins

All SPI displays share SPI0 (MOSI BCM10, SCLK BCM11, CE0 BCM8). DC and RESET
are free GPIOs; the project wiring uses BCM22 and BCM27. Never run two
renderers on the same display or pins: stop `sonoscdplayer-oled.service`
before testing another module.
