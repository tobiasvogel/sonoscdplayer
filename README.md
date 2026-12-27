# SonosCDPlayer

**Your CDs, straight to Sonos.**

SonosCDPlayer is an open-source DIY audio CD player for Sonos. A Raspberry Pi
reads the disc in a USB optical drive and streams it to a speaker or group over
your local network. Insert a CD, select your speakers and press Play. A display,
buttons and rotary encoder let you use the player without a phone. An optional
browser interface gives you access from another device on the same network.

The player streams CD audio as 44.1 kHz, 16-bit stereo PCM over HTTP. It reads
ahead into a bounded RAM buffer and keeps no permanent audio copies. Playback
uses the local network. Online metadata lookups are optional.

## What you can do

- **Play CDs from the device.** Play, pause, resume, stop, skip tracks, eject and
  adjust volume with physical controls. The OLED shows disc and playback status
  and provides menus for Sonos, Wi-Fi, language and power.
- **Play to a Sonos speaker or group.** Select a target once and keep it across
  restarts. In the default queue mode, Sonos receives the CD's tracks as a block,
  so track changes from the Sonos app also reach the player. The player checks
  the target before starting and cleans up the queue entries and temporary
  groups it owns.
- **See and edit CD information.** The player reads CD-TEXT and can look up
  metadata and cover art through MusicBrainz. The web client lets you choose a
  release and edit titles, artists and covers. The local CD library keeps
  metadata, artwork and manual corrections. GnuDB is an optional fallback and
  stays disabled by default.
- **Use a browser on your LAN.** The web client shows playback, offers transport
  controls and lets you manage the CD library and device settings. You can also
  [set up Wi-Fi](docs/NETWORK_SETUP.md) directly on the player or through a
  temporary setup hotspot.

The Sonos app can show the current title, artist and album. Its queue view hides
the player's HTTP track entries, and the app does not show their cover art.
Skipping in the Sonos app still works in queue mode. Keep the web client on a
trusted LAN. Its [JSON API](docs/WEB_CLIENT_API.md) is experimental.

## Hardware

| Component | Reference setup |
| --- | --- |
| Computer | Raspberry Pi 4 running Raspberry Pi OS |
| Optical drive | USB CD/DVD drive with audio CD support. Power the drive through a suitable USB hub if needed. |
| Sonos | A speaker or group on the same local network |
| Display | Waveshare 128×128 OLED with SSD1327 (grayscale) or SSD1351 (RGB), connected by SPI |
| Controls | Buttons and a rotary encoder. The reference build uses a custom control PCB. |
| Optional hardware | Power and connection LEDs, APDS-9306 ambient light sensor for automatic brightness |

The ASUS SDRW-08U1MT, Panasonic/Matshita BD-MLT UJ265 and LG GTC0N passed the
project's drive check. Spin-down and wake-up were verified with the ASUS drive
on a powered USB hub. Use the [drive check](docs/DRIVE_CHECK.md) to evaluate
another drive. The [display guide](docs/DISPLAYS.md) lists supported and
evaluated modules, including diagnostic drivers for SH1107 and ST7735S.

The repository includes enclosure parts for 3D printing. See the
[project website](https://sonoscdplayer.diy) for build information.

## Install and configure

SonosCDPlayer is a working DIY prototype. The tagged baseline is
[v0.9.0](https://github.com/tobiasvogel/sonoscdplayer/tree/v0.9.0). This README
follows development on `main`. See the [changelog](CHANGELOG.md) for the
differences between a tagged version and `main`.

For the current installer, use the `SonosCDPlayer-vX.Y.Z-software.zip` and its
SHA-256 checksum from [GitHub Releases](https://github.com/tobiasvogel/sonoscdplayer/releases)
when those assets are available. For testing development builds, follow the
[local package instructions](docs/RELEASE.md#building-a-software-package-locally).
In the extracted software folder on the Pi, preview setup and then run the
interactive installer:

```sh
bash scripts/setup.sh --dry-run
sudo bash scripts/setup.sh --apply
```

Select the components for your build and review the GPIO assignments against
your wiring. Setup installs the program to `/opt/sonoscdplayer` and configures
the selected systemd services. The [configuration guide](docs/CONFIGURATION.md)
covers the three TOML files in `/etc/sonoscdplayer/`. The player stores the CD
library and changes made through the device or web UI in
`/var/lib/sonoscdplayer/`.

If you enabled the web client, open `http://<hostname>.local/` on the LAN.
Setup offers `sonoscdplayer` as the hostname. The web service also listens on
port `8081`. Legacy v0.9.0 installations moving to the new layout need the
[setup and update procedure for their installation type](docs/RELEASE.md).

## Development status

Core CD playback, solo and group playback on Sonos, physical transport controls,
disc ejection and both OLEDs have been tested on reference hardware.
The current development branch also includes updates for `/opt` installations,
CD library ZIP export and import, and a display switch workflow with recovery
from the web client or over SSH. End-to-end checks of these newer workflows on
the Pi are still in progress. Broader hardware compatibility, longer-running
tests and a complete assembly guide remain open.

## Documentation

| Topic | Guide |
| --- | --- |
| Setup and operation | [Configuration](docs/CONFIGURATION.md), [Wi-Fi](docs/NETWORK_SETUP.md), [power button](docs/POWER_BUTTON.md), [status LEDs](docs/STATUS_LEDS.md), [standby](docs/STANDBY.md), [start buffer](docs/START_BUFFER.md), [logs](docs/LOGS.md) |
| Hardware | [Drive check](docs/DRIVE_CHECK.md), [display options](docs/DISPLAYS.md), [display setup and switching](docs/DISPLAY_CONFIGURATION.md), [display themes](docs/THEMES.md), [case fan](docs/FAN.md) |
| Display UI | [Languages](docs/I18N.md), [shutdown and restart screens](docs/SHUTDOWN_SCREENS.md) |
| Software versions | [Releases and updates](docs/RELEASE.md), [changelog](CHANGELOG.md) |
| Development | [Architecture](docs/ARCHITECTURE.md), [code reference](https://tobiasvogel.github.io/sonoscdplayer/), [web API](docs/WEB_CLIENT_API.md), [adding a display](docs/ADDING_A_DISPLAY.md), [adding inputs](docs/ADDING_INPUTS.md) |

## Contributing

Hardware test reports, fixes, translations, documentation and enclosure designs
are welcome. For a substantial change, open an
[issue](https://github.com/tobiasvogel/sonoscdplayer/issues) first. Include the
software version and relevant hardware when reporting a problem. Keep
credentials, private network details, Sonos identifiers and CD audio recordings
out of contributions.

Run `python3 -m pytest` from the repository root with the development
dependencies installed. GitHub Actions runs the suite on Python 3.11 and 3.13.
Start with the [architecture guide](docs/ARCHITECTURE.md) for the source layout
and test conventions.

## License

See the [GNU General Public License, version 2](LICENSE).

SonosCDPlayer is an independent project. Sonos is a trademark of Sonos, Inc.
