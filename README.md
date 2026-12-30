# SonosCDPlayer

**Your CDs, straight to Sonos.**

[Project website](https://sonoscdplayer.diy) · [Documentation](#documentation) ·
[Code reference](https://tobiasvogel.github.io/sonoscdplayer/) ·
[Releases](https://github.com/tobiasvogel/sonoscdplayer/releases) ·
[Changelog](CHANGELOG.md)

SonosCDPlayer turns a Raspberry Pi and a USB CD drive into a CD player for
Sonos. Insert a CD, pick your speakers and press Play: the Pi reads the disc and
streams it over the local network to a Sonos speaker or group. Buttons, a rotary
encoder and a small display work without a phone; an optional web client does
the same from a browser.

![Display screens: playback and speaker selection on a 128×128 color OLED and on the round 240×240 LCD](docs/design/readme-displays.png)

*Rendered previews of the display screens (example data), made with
`tools/theme_preview.py` and `tools/round_display_preview.py`.*

> **Building one?** The [project website](https://sonoscdplayer.diy) introduces
> the player, shows community builds and keeps the list of hardware that is
> known to work. This repository is the source code and the technical
> documentation.

## How it works

The player streams CD audio as 44.1 kHz, 16-bit stereo PCM over HTTP. A track
server on the Pi reads the disc with cdparanoia into a bounded RAM buffer and
Sonos fetches the tracks from it as WAV; nothing is written to disk. Sonos
receives the whole CD as a block in its queue, so skipping in the Sonos app works
too. Metadata comes from CD-TEXT and, optionally, MusicBrainz (GnuDB support is
built in but locked until GnuDB confirms the registration), and is
kept in a local CD library.

The software is a handful of small systemd services that talk over local Unix
sockets: the **player** (drive, Sonos, metadata), the **display** (screens and
menus), **buttons**, **LEDs**, an optional **web client** and an optional
**light sensor** daemon. Only the player talks to the drive and to Sonos.
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) has the diagram, the rules the code
follows and where to change what.

## Features

- **On the device**: play, pause, stop, skip, volume and eject with buttons and
  a rotary encoder; menus for speakers, Wi-Fi, language, standby and power.
- **Sonos**: one speaker or a group, kept across restarts; the player checks
  the speakers before it starts and only ever touches its own stream and
  groups.
- **Fast start**: an optional start buffer fills while the player is idle, so
  playback begins about 3 seconds after Play; a slow or worn disc falls back to
  faster reading instead of running dry.
- **CD information**: CD-TEXT, MusicBrainz lookups with release choice, cover
  art, manual corrections, a local library with ZIP export and import.
- **Web client** on the LAN: playback, library, settings, Wi-Fi setup, display
  switching with recovery, and an *About* page with a log download for
  support requests.
- **Care**: the drive spins down when idle (EJECT still opens the tray at
  once), the display and LEDs go into standby, optional ambient light sensor and
  case fan, display themes.

## Hardware

| Part | Supported |
| --- | --- |
| Computer | Raspberry Pi 4 with Raspberry Pi OS (reference) |
| CD drive | USB CD/DVD drive that reads audio CDs, on a powered USB hub if needed. Check yours with the [drive check](docs/DRIVE_CHECK.md). |
| Display | 128×128 OLED (SSD1327 grayscale, SSD1351 color), 128×64 OLED (SH1107), 160×128 LCD (ST7735S), 240×240 round LCD (GC9A01), character LCD 16×2 or 20×4 (HD44780 with I2C backpack). See [displays](docs/DISPLAYS.md) for the state of each. |
| Controls | Buttons and a rotary encoder; the reference build uses a custom control board. See [adding inputs](docs/ADDING_INPUTS.md). |
| Optional | Power and network LEDs, APDS-9306 ambient light sensor, GPIO case fan |
| Sonos | A speaker or group on the same local network |

The 3D-printable enclosure is in [`3d-model/`](3d-model) (SolidCraft source)
and [`printed parts/`](printed%20parts) (print-ready files). Hardware that the
community reports as working is listed on the
[project website](https://sonoscdplayer.diy).

## Install

1. Download `SonosCDPlayer-vX.Y.Z-software.zip` and its SHA-256 checksum from
   [GitHub Releases](https://github.com/tobiasvogel/sonoscdplayer/releases),
   check the checksum and unpack the ZIP on the Pi.
2. In the unpacked folder, preview the setup, then run it:
   ```sh
   bash scripts/setup.sh --dry-run
   sudo bash scripts/setup.sh --apply
   ```
   Setup asks for the components of your build and checks the GPIO pins. It
   installs the program to `/opt/sonoscdplayer`, the configuration to
   `/etc/sonoscdplayer/` and keeps the CD library in `/var/lib/sonoscdplayer/`.
3. Open `http://sonoscdplayer.local/` if you installed the web client.

[Configuration](docs/CONFIGURATION.md) explains the settings;
[releases and updates](docs/RELEASE.md) covers updating, adding a component
later and older installations.

## Development

```sh
git clone https://github.com/tobiasvogel/sonoscdplayer.git
cd sonoscdplayer
python3 -m pip install -r requirements.txt pytest
python3 -m pytest
```

The tests need no Pi, drive or Sonos speaker; GitHub runs them on Python 3.11
and 3.13 together with `ruff`. On Debian, install `build-essential` and
`fonts-dejavu-core` as GitHub does; tests that need a C compiler are skipped
without one. Code, comments and documentation are in English.
Names are long and explicit rather than short, and every module and every public
class, function and method has a docstring (a test checks this). The
[code reference](https://tobiasvogel.github.io/sonoscdplayer/) is built from
these docstrings and published from `main` after every change whose tests pass.

Good places to start:
[architecture](docs/ARCHITECTURE.md),
[adding a display](docs/ADDING_A_DISPLAY.md),
[adding inputs](docs/ADDING_INPUTS.md),
[web API](docs/WEB_CLIENT_API.md) (experimental).

## Status

Playback on single speakers and groups, the controls, eject and spin-down, the
start buffer, the SSD1327, SSD1351 and GC9A01 displays and display switching
are confirmed on the reference hardware. The state of the other displays is
listed in [docs/DISPLAYS.md](docs/DISPLAYS.md), all changes in the
[changelog](CHANGELOG.md).

Known limits: the Sonos app hides the player's queue entries and does not show
their cover art; the web client is meant for a trusted home network.

## Documentation

| Topic | Guides |
| --- | --- |
| Setup and operation | [Configuration](docs/CONFIGURATION.md), [Wi-Fi](docs/NETWORK_SETUP.md), [power button](docs/POWER_BUTTON.md), [status LEDs](docs/STATUS_LEDS.md), [standby](docs/STANDBY.md), [start buffer](docs/START_BUFFER.md), [logs](docs/LOGS.md) |
| Hardware | [Drive check](docs/DRIVE_CHECK.md), [displays](docs/DISPLAYS.md), [display setup and switching](docs/DISPLAY_CONFIGURATION.md), [display themes](docs/THEMES.md), [case fan](docs/FAN.md) |
| Display UI | [Languages](docs/I18N.md), [shutdown and restart screens](docs/SHUTDOWN_SCREENS.md) |
| Versions | [Releases and updates](docs/RELEASE.md), [changelog](CHANGELOG.md) |
| Development | [Architecture](docs/ARCHITECTURE.md), [code reference](https://tobiasvogel.github.io/sonoscdplayer/), [web API](docs/WEB_CLIENT_API.md), [adding a display](docs/ADDING_A_DISPLAY.md), [adding inputs](docs/ADDING_INPUTS.md) |

## Contributing

Fixes, hardware reports, translations, documentation and enclosure designs are
welcome. For a larger change, please open an
[issue](https://github.com/tobiasvogel/sonoscdplayer/issues) first. When you
report a problem, include the software version (*About* page) and your
hardware. Keep passwords, network details, Sonos IDs and CD audio out of issues
and pull requests. The *About* page leaves them out; its log download replaces
speaker IDs and home paths but keeps local IP addresses, so check it before
posting.

## License

[GNU General Public License, version 2](LICENSE).

SonosCDPlayer is an independent project. Sonos is a trademark of Sonos, Inc.
