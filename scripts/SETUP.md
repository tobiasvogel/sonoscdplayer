# Installing SonosCDPlayer

This guide installs the CD player on a Raspberry Pi with Raspberry Pi OS Lite.
The setup script installs the program to `/opt/sonoscdplayer`, asks a few
questions and prepares everything for the first start.

## Before you start

- Raspberry Pi with Raspberry Pi OS Lite (64-bit), flashed with Raspberry Pi
  Imager. In the Imager settings, set a host name, a user with password, WLAN
  and SSH. This user runs the player services.
- The hardware is wired: USB CD drive, display, buttons, rotary encoder and
  LEDs (see the [parts list](../docs/SONOSCDPLAYER_PARTS_LIST.md)).
- Network access for the Pi.

## 1. Get the software

Download `SonosCDPlayer-vX.Y.Z-software.zip` from the latest
[release](https://github.com/tobiasvogel/sonoscdplayer/releases), copy it to
the Pi and unpack it:

```sh
unzip SonosCDPlayer-vX.Y.Z-software.zip
cd SonosCDPlayer-vX.Y.Z-software
```

Alternatively clone the repository with `git clone`.

## 2. Run the setup

Preview first (changes nothing), then install:

```sh
sudo bash scripts/setup.sh --dry-run
sudo bash scripts/setup.sh --apply
```

The setup asks:

1. **Service account:** the user who runs the player. The suggestion is the
   account you are logged in with.
2. **Install everything?** Recommended for a new device: press Enter. Answer
   `n` to choose components one by one. "Everything" includes renaming the Pi
   to `sonoscdplayer`, so that it is reachable as `sonoscdplayer.local`.
3. **Summary:** check the list, then answer `y` to install.
4. **Wiring:** the setup shows display, LEDs, buttons and encoder as configured.
   Answer `y` if this matches your wiring, `e` to change it, `c` to stop.

The setup installs packages and a Python environment, enables SPI and I2C,
builds the boot and shutdown screens and installs the services. It never
upgrades the operating system and never reboots on its own.

Every question can also be answered with an option, and `--yes` skips the two
confirmations (summary and wiring); see `bash scripts/setup.sh --help`.

Then restart once:

```sh
sudo reboot
```

## 3. First start

- The display shows the start screen, then the player.
- Choose a Sonos speaker in the device menu, insert a CD and press PLAY.
- Open the web client in a browser in the local network:
  `http://sonoscdplayer.local/` (if you kept your own host name:
  `http://<host name>.local/`; port 8081 works as well).
- To set up WLAN from the device, hold CONNECT for 10 seconds and follow the
  display.
- After 5 minutes without playback and without a key press the display switches
  off and the LEDs dim ([Standby](../docs/STANDBY.md)); any key wakes it.

## Configuration

The configuration is in `/etc/sonoscdplayer/` (`player.toml`, `interface.toml`,
`ui.toml`). The setup creates missing files only and never overwrites existing
ones. To change settings, use the configuration wizard:

```sh
cd /opt/sonoscdplayer
sudo .venv/bin/python tools/configure.py --apply
```

To keep the configuration of an earlier installation, copy the three files to
`/etc/sonoscdplayer/` **before** running the setup; the setup then shows and
uses this wiring.

## Your CD library

Stored CDs, manual corrections and covers are in `/var/lib/sonoscdplayer/`.
Back them up and move them to another device in the web client: Settings,
CD library, *Back up and transfer*.

## Changing the display

See [Display configuration](../docs/DISPLAY_CONFIGURATION.md#change-the-display-on-an-installed-device).

## Updating

Download and unpack the new release on the Pi, then, while nothing is playing:

```sh
sudo bash SonosCDPlayer-vX.Y.Z-software/scripts/update.sh
```

The update keeps your configuration and CD library, brings services and
screens up to date and restarts the player. `--dry-run` shows what it would do.
In a Git checkout in `/opt/sonoscdplayer`, run `sudo git pull` there and then
`sudo bash /opt/sonoscdplayer/scripts/update.sh`.

### Adding a component later

The web client or the light sensor can be added to an existing installation:

```sh
sudo bash /opt/sonoscdplayer/scripts/update.sh --add web
sudo bash /opt/sonoscdplayer/scripts/update.sh --add sensor
```

`--add sensor` also turns on automatic display and LED brightness and enables
I2C if needed; then restart once. Details: [Release and update](../docs/RELEASE.md#adding-a-component-later).

## Problems

Show the status and the last messages of the services:

```sh
systemctl status sonoscdplayer.target sonoscdplayer-web.service --no-pager
journalctl -b -u 'sonoscdplayer*' --no-pager | tail -50
```

Please remove IP addresses, speaker names and speaker IDs before posting logs
in an issue.
