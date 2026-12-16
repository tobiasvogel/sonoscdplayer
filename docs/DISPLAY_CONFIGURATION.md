# Display selection from configuration

The live service, firmware splash builder and native shutdown builders use
the same `[display]` table in `player.toml`. Runtime backends currently supported:
**SSD1327** (128x128 grayscale), **SSD1351** (128x128 RGB565), **SH1107** (128x64
monochrome, landscape), **ST7735S** (160x128 RGB565, landscape), **GC9A01**
(240x240 RGB565, round) and the character LCDs **HD44780** 16x2 and 20x4 (on
a PCF8574 I2C backpack: `hd44780_16x2`, `hd44780_20x4`). SH1107, ST7735S,
GC9A01 and the character LCDs show the same screens (status, menus, notices)
in a layout made for their size and shape; the character LCDs as text.
Shutdown screens exist for all; the firmware boot splash for SSD1327, SSD1351
and SH1107 (the ST7735S and GC9A01 need pauses during their setup and their
backlight sits on the SPI MISO pin; the character LCDs are on I2C; all of
them show the start screen once the display service runs). No automatic
hardware detection is attempted.

For the tested Waveshare SSD1351 module and enclosure wiring:

```toml
[display]
controller = "ssd1351"
interface = "spi"
spi_bus = 0
spi_device = 0
dc_pin = 22
rst_pin = 27
rotation = 0
color_order = "rgb"
spi_hz = 2000000
contrast = 128
ambient_auto = true
adopt_boot_splash = false
preserve_on_exit = false
recover_on_error = true
```

Keep the actual wiring values when switching controller. GPIO9 is unused by
both OLEDs. Power off and disconnect power before replacing hardware. The
software choice itself is `controller = "ssd1327"` or `"ssd1351"`; no controller
flags, Python edits, backend environment variables or different systemd units
are needed. Both use `sonoscdplayer-oled.service`, including real player status,
encoder/menu events, target RPC, volume, language and Wi-Fi setup.

The existing layout is shared. Color is preserved until the output adapter;
the grayscale backend keeps its established packed-frame output. Rotation and
RGB/BGR selection are implemented for SSD1351. The SSD1327 backend currently
requires rotation 0 and the default color order. Unsupported combinations fail
before hardware is opened. Both currently require SPI0/CE0.

## Change the display on an installed device

Use the configuration wizard on the device. It audits the pins, saves the
current configuration and writes only `[display]`:

```sh
cd /opt/sonoscdplayer
sudo .venv/bin/python tools/configure.py --apply --display-switch
```

Choose the new display in the display section, finish, review the pin audit and
type `SWITCH`. Pin conflicts, unknown assignments, a running CD and an owned
Sonos session stop the switch before anything is written. The wizard then

1. saves `player.toml` as `player.toml.display-backup` (same owner and mode),
2. writes the new `[display]` values,
3. rebuilds the boot splash, the managed `config.txt` block and the installed
   shutdown programs for the new display. If this fails, the previous
   configuration is written back and rebuilt.

Then power off (`sudo poweroff` or *Shut down* in the menu). Until power-off the
old display keeps running; instead of the normal shutdown screen it shows
"Displaywechsel" / "Display change": wait until the Raspberry Pi has shut down
completely, disconnect power, connect the new display and power on.

Playback, buttons and the web client do not depend on the display service, so
they keep working when the new display stays dark. In the web client, Settings,
Display, *Display switch*:

- **Keep new display** deletes the saved configuration.
- **Restore previous** puts it back, rebuilds the screens and powers the device
  off. Then disconnect power, reconnect the previous display and power on.

The same over SSH:

```sh
sudo .venv/bin/python tools/configure.py --display-keep
sudo .venv/bin/python tools/configure.py --display-restore
```

There is one saved configuration only: a new switch is refused until the
previous one was kept or restored. The web client starts the fixed root unit
`sonoscdplayer-display-backup@restore.service` or `@keep.service`; the polkit
rule `50-sonoscdplayer-display.rules` lets only the service account start these
two, and setup installs both together with the web client.

## Refresh the screens

After new artwork or texts, or after editing `[display]` in `player.toml` by
hand (with the matching module connected), rebuild the boot splash, the managed
`config.txt` block and the installed shutdown programs, then restart the
display service:

```sh
cd /opt/sonoscdplayer
sudo PYTHON=.venv/bin/python sh tools/install_screens.sh     # --dry-run first if you like
sudo systemctl restart sonoscdplayer-oled.service
```

Firmware and late-shutdown executables cannot read TOML themselves; they are
generated from it here. The firmware splash takes effect at the next boot.
Missing splash assembly tooling with an existing boot program is an error,
rather than permission to reuse stale bytes. The stable managed boot filename
is `display.bin`; the boot-config tool migrates the former
`splash_screen=ssd1327.bin` setting.

For the Waveshare SH1107 (SKU 18179) and ST7735S (SKU 13892) modules:

```toml
[display]
controller = "sh1107"       # 128x64, drawn in landscape
rotation = 270              # 90 or 270, depending on how the module is mounted
dc_pin = 22
rst_pin = 27
```

```toml
[display]
controller = "st7735s"      # 160x128, drawn in landscape
rotation = 270              # 90 or 270
color_order = "rgb"
dc_pin = 22
rst_pin = 27
backlight_pin = 9           # BL wire on SPI MISO; setup writes dtoverlay=spi0-1cs,no_miso
```

For the Waveshare 1.28" round LCD (SKU 19192):

```toml
[display]
controller = "gc9a01"       # 240x240, round
rotation = 0                # 0, 90, 180 or 270, depending on how the module is mounted
color_order = "rgb"
dc_pin = 22
rst_pin = 27
backlight_pin = 9           # BL wire on SPI MISO; setup writes dtoverlay=spi0-1cs,no_miso
```

For a character LCD on a PCF8574 I2C backpack (SDA to BCM2, SCL to BCM3,
3.3 V; I2C must be on: setup asks, or `sudo raspi-config nonint do_i2c 0`):

```toml
[display]
controller = "hd44780_20x4" # or hd44780_16x2
interface = "i2c"           # may be left out: follows the controller
i2c_address = 0x27          # 0x27 (PCF8574) or 0x3F (PCF8574A); i2cdetect -y 1 shows it
```

The LCD's contrast is the potentiometer on the backpack; `contrast = 0`
switches the light off, any other value on. See [HD44780](HD44780.md).

The ST7735S and GC9A01 have no contrast control: `contrast` and `ambient_auto`
dim their backlight instead. `backlight_control` sets how:

| `backlight_control` | Dimming | Pins | Note |
|---|---|---|---|
| `auto` (default) | yes | any | hardware PWM on BCM12/13/18/19, otherwise software PWM |
| `software_pwm` | yes | any free pin, also 9 | timed by software: at low brightness the light may flicker slightly under load |
| `hardware_pwm` | yes | 12, 13, 18 or 19 | flicker-free; setup writes `dtoverlay=pwm,pin=…` into `config.txt`; restart afterwards |
| `switch` | no | any | on/off only |

Hardware PWM uses the kernel's `/sys/class/pwm` (PWM channels of the Raspberry
Pi 4: BCM12 and 18 = channel 0, BCM13 and 19 = channel 1); Raspberry Pi OS lets
the `gpio` group use it. BCM12 and 13 usually drive the status LEDs, so 18 or
19 are the practical choices. Brightness 0 is the dimmest readable level;
standby switches the light off.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `controller` | `ssd1327` | Registered runtime backend |
| `interface` | follows the controller | `spi`; `i2c` for the character LCDs |
| `spi_bus`, `spi_device` | `0`, `0` | SPI0/CE0 |
| `dc_pin`, `rst_pin` | `25`, `24` | BCM control pins; enclosure uses 22/27 |
| `rotation` | `0` | SSD1351, GC9A01: 0/90/180/270; SH1107, ST7735S: 90/270 (landscape) |
| `color_order` | `rgb` | SSD1351, ST7735S, GC9A01: rgb/bgr |
| `backlight_pin` | `-1` | ST7735S, GC9A01: BCM pin of BL (usually 9); -1 for the others |
| `backlight_control` | `auto` | auto, software_pwm, hardware_pwm or switch (see above) |
| `spi_hz` | `2000000` | 100 kHz..8 MHz |
| `contrast` | `128` | Common initial brightness scale, 0..255 |
| `ambient_auto` | `false` | Existing APDS9306 brightness control |
| `adopt_boot_splash` | `false` | Adopt matching firmware initialization/RAM |
| `preserve_on_exit` | `false` | Preserve frame during coordinated handover |
| `recover_on_error` | `false` | One reinitialization after a reported SPI (or I2C) error |
| `i2c_bus`, `i2c_address` | `1`, `0x27` | Character LCDs: bus and address of the PCF8574 backpack |

For SSD1351, 0..255 maps to C7 levels 0..15. This gives sixteen brightness
steps; zero is minimum current, not display-off. Ambient control uses the same
mapping and suppresses duplicate C7 writes within a level. Display-off remains
a distinct command. The driver can preserve/adopt existing RAM without reset.
Only set `adopt_boot_splash=true` after generating matching firmware assets.
The shutdown sentinel can still request preservation during system shutdown.

## Existing installations

This refactor removes display-behavior flags from both the versioned frontend
unit and `render_runtime_units.py`. Install the updated generic unit once using
the project's normal unit deployment workflow. Older local units/drop-ins may
still explicitly pass `--ambient-auto`, `--adopt-boot-splash`, `--contrast` or
`--oled-recover-on-error`; those diagnostic/compatibility overrides continue to
win over configuration until removed during this migration. Subsequent display
changes use only `[display]` and the common apply command.

The standalone diagnostic still accepts its own explicit GPIO and test-pattern
arguments. It does not change the runtime configuration.

Hardware status: SSD1351 diagnostics and RGB overview/menu previews were verified
on the project module. The live-service binding and the new logo in startup/shutdown screens have
also been confirmed on the Pi. These hardware results cover the tested module
and wiring; longer-term operation and other module variants remain separate checks. In particular,
do not infer panel operation from successful write-only SPI transfers. Small
status-font readability is a separate follow-up for both 128x128 OLEDs.

## Software validation

Validated with Python 3.13: 350 UI tests, 165 hardware/driver tests and 84
configuration/deployment tests passed, plus an additional rotation/boot-name
migration test. The UI set includes the new live-service and native-C mock
protocol tests. One native transport build test was skipped on macOS. Tests
requiring Unix socket binding, unavailable pytest modules or Linux system
facilities were excluded; this is not a claim that the entire Linux suite ran.
Shell syntax checks for all four modified build/install scripts also passed.

## Startup and shutdown logo

The start, shutdown, restart and please-wait artwork uses the geometry of
`docs/logo_new.svg`. Its colored display source is packaged as
`src/sonoscdplayer/assets/screens/logo.svg`, using the supplied palette:

| Logo element | RGB color |
|---|---|
| Speaker enclosure and ring | `#eee9e1` |
| CD and sound waves | `#f5a94a` |
| CD details | `#1a1816` |
| Screen background | `#000000` |

The 128x128 PNG artwork is packaged with the application. RGB outputs preserve
its colors through runtime startup, menu shutdown screens, firmware splash and
native shutdown frame generation. Grayscale outputs retain their monochrome
path. Localized text remains white. The safe-screen power symbol is unchanged.

After updating this artwork, run the same configuration apply command to rebuild
installed firmware/shutdown artifacts. A frontend restart alone does not change
previously compiled firmware or shutdown frames. The new boot image appears on
the next boot; the apply command does not reboot the Pi.

On the SH1107 (128x64) the screens show a smaller icon above the text; on the
ST7735S the 128x128 screen is centered on the 160x128 panel; on the round
GC9A01 icon and text are laid out for the 240x240 circle
(`sonoscdplayer/ui/displays/system_screen_frames.py`). A custom start image
for the GC9A01 is shown unchanged if it is 240x240 pixels (keep its content
inside the circle); other sizes are fitted into the square inside the circle.
The character LCDs show the texts alone, centered (a custom start image
cannot be shown there).

Developers can regenerate the packaged PNGs with `python3 tools/build_logo_screens.py`
using CairoSVG, or supply a transparent square PNG export of the colored SVG
with `--rasterized-logo /path/to/export.png`. SVG rasterization is a development
step; normal deployment and the Pi runtime do not need CairoSVG or an SVG renderer.
The source geometry and exact palette are checked alongside runtime and compiled
frame payloads; 116 focused notice/runtime/system-screen tests passed locally.

## Merge preparation validation

After integrating main through `987bcfd37baab2530e26a0d05314677e2eb763b2`,
639 focused tests and 539 subtests passed with Python 3.13 and the project's
Pillow 11.3 dependency. This covers the UI, all display drivers, display
configuration/deployment, the screen generators and the latest drive-lock
permission tests. One Linux-native build was skipped and ten tests requiring
restricted Unix sockets or Linux-native shutdown builds were deselected.
`git diff --check` passed.

A broader suite attempt passed 1275 tests before stopping on Unix-socket
permission errors and missing Linux headers on the macOS test host. Examples
of both failure categories were reproduced on unchanged main. These results
do not claim a complete Linux suite pass; run `python3 -m pytest` on the Pi
for that final platform verification.

## Saving what the display shows

For debugging or documentation, save the current display content as a PNG:

```sh
sudo python3 /opt/sonoscdplayer/tools/display_snapshot.py            # display-<time>.png
sudo python3 /opt/sonoscdplayer/tools/display_snapshot.py -o menu.png --scale 1
```

The display cannot be read back, so the display service saves the last picture
it sent (on `SIGUSR1`) to `/run/sonoscdplayer/display.png`; the tool fetches it
and enlarges it with sharp pixels (`--scale 1..8`, default 4). The picture shows
the panel's real gray levels or colors. In standby the panel is dark; the tool
says so and saves what it would show.
