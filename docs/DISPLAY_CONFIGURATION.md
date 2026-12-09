# Display selection from configuration

The live service, firmware splash builder and native shutdown builders use
the same `[display]` table in `player.toml`. Runtime backends currently supported:
**SSD1327** (128x128 grayscale) and **SSD1351** (128x128 RGB565). Other catalogued
displays remain diagnostic-only. No automatic hardware detection is attempted.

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

Then power off (`sudo poweroff`), disconnect power, connect the new display and
power on. Until power-off the old display keeps running; its shutdown screen may
stay dark because the shutdown programs were already built for the new one.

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

## Apply the configuration

To refresh the installed screens for an unchanged display (for example after
new artwork or texts), or after editing `player.toml` by hand, preview:

```sh
python3 tools/apply_display_config.py
```

Then apply the same configuration to installed display artifacts and restart
the frontend:

```sh
python3 tools/apply_display_config.py --apply
```

`--config /path/to/player.toml` is available for a nonstandard config location.
The installed service must read that same path. This command validates first,
stops only the frontend, refreshes firmware/installed shutdown programs through
the common screen installer, then restarts the same frontend. It never changes
the TOML, requests power-off, or reboots. A failed refresh stops the apply before
the frontend restart; fix the error and apply again. The physical module must
already match the configuration. Do not apply a different controller to a
connected module just to inspect its UI.

Firmware and late-shutdown executables cannot read TOML themselves. They are
generated from it when applying changes; the early firmware splash takes effect
on the next boot. Do not merely restart the frontend while retaining compiled
artifacts for a different controller. Missing splash assembly tooling with an
existing boot program is an error, rather than permission to reuse stale bytes.
The stable managed boot filename is now `display.bin`; the boot-config tool
migrates the project's former `splash_screen=ssd1327.bin` setting.

The experimental exitrd keeps its existing installation/confirmation workflow
when already installed. It is not automatically enabled by changing a display.
Its builder now selects the backend from the same TOML, without a separate
`BACKEND` choice. The ordinary shutdown hook/display builders do likewise.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `controller` | `ssd1327` | Registered runtime backend |
| `interface` | `spi` | Validated interface |
| `spi_bus`, `spi_device` | `0`, `0` | SPI0/CE0 |
| `dc_pin`, `rst_pin` | `25`, `24` | BCM control pins; enclosure uses 22/27 |
| `rotation` | `0` | SSD1351: 0/90/180/270 |
| `color_order` | `rgb` | SSD1351: rgb/bgr |
| `spi_hz` | `2000000` | 100 kHz..8 MHz |
| `contrast` | `128` | Common initial brightness scale, 0..255 |
| `ambient_auto` | `false` | Existing APDS9306 brightness control |
| `adopt_boot_splash` | `false` | Adopt matching firmware initialization/RAM |
| `preserve_on_exit` | `false` | Preserve frame during coordinated handover |
| `recover_on_error` | `false` | One reinitialization after a reported SPI error |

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
