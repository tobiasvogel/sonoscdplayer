# Releases and updates

SonosCDPlayer has one version number in [`VERSION`](../VERSION), following
`MAJOR.MINOR.PATCH`: PATCH for fixes, MINOR for new functions or changed
behaviour, MAJOR once a change needs manual steps beyond the ones below.
Changes for users are listed in [`CHANGELOG.md`](../CHANGELOG.md).

Check which version runs:

```sh
(cd src && python3 -m sonoscdplayer.system.version)  # e.g. "SonosCDPlayer 0.9.0 (2b620d4)"
journalctl -u sonoscdplayer-player.service -b | grep '\[version\]'
```

The player status reply also carries it under `software` (`version`, and
`commit` in a git checkout; `-dirty` means local changes).

## Making a release

Run from the repository root on an up-to-date `main`.

1. **Tests pass**: the *tests* workflow on GitHub is green for the last
   commit (Python 3.11 and 3.13, runs on every push), and on the device
   `python3 -m pytest` passes too.
2. **Device test done** for everything listed under *Unreleased* in the
   changelog that touches playback, buttons, display or network.
3. **No private data**: no speaker names, Sonos UIDs, home paths, account
   names or passwords in the changes since the last release
   (`git diff v<last>..HEAD`; `python3 -m pytest -k local_paths` checks for home paths and account names).
4. **Version and changelog**: put the new number into `VERSION`, rename
   *Unreleased* in `CHANGELOG.md` to `## <number> – <date>` and start a new,
   empty *Unreleased* section. The test suite checks that the number in
   `VERSION` appears in the changelog.
5. **Commit and tag**:
   ```sh
   git commit -am "release: <number>"
   git tag -a v<number> -m "SonosCDPlayer <number>"
   git push origin main v<number>
   ```
   Create and publish a GitHub release from the tag with the changelog
   section as text. Publishing (not merely pushing a tag) triggers the
   `software release` workflow, which checks the tag against `VERSION` and
   attaches the software ZIP and its SHA-256 checksum. Verify both assets
   are present and the workflow succeeded. Existing assets are never
   overwritten; review any partial upload before retrying.

## Building a software package locally

From the repository root, with Git and Python 3.11 or newer installed:

```sh
python3 tools/build_software_release.py
```

This creates `build/releases/SonosCDPlayer-vX.Y.Z-software.zip` and the
corresponding `.zip.sha256` file. `X.Y.Z` comes from `VERSION` in committed
`HEAD`. Uncommitted changes (including staged changes), untracked files,
CAD/PCB directories and development tests are not packaged. Commit the
intended changes locally before building; a tag, push or GitHub release is
not required. Use `--output-dir <directory>` to build into another directory
without overwriting an earlier package. The builder uses the same
`program_files()` selection as the installer and validates the resulting ZIP.

Install the extracted package as described in [Setup](../scripts/SETUP.md).
The checksum detects corruption but is not a cryptographic signature.

## Updating an installation in /opt/sonoscdplayer

Unpack the new software ZIP on the device and run its update script while
nothing is playing:

```sh
sudo bash SonosCDPlayer-vX.Y.Z-software/scripts/update.sh --dry-run   # plan only
sudo bash SonosCDPlayer-vX.Y.Z-software/scripts/update.sh
```

It replaces the program (the Python environment, `/etc/sonoscdplayer` and the
CD library in `/var/lib/sonoscdplayer` stay), installs missing packages and
Python packages, brings the services and polkit rules of the installed
components up to date (read from the installed files; local drop-ins are kept),
rebuilds the light sensor helpers and the boot and shutdown screens, and
restarts the services.

If `/opt/sonoscdplayer` is a Git checkout (for development), update it with
`sudo git pull` instead and then run `sudo bash /opt/sonoscdplayer/scripts/update.sh`.
Installations of 0.9.0, which ran from a checkout with the venv in
`/opt/sonoscdplayer/.venv`, are not updated: install them anew with setup.

### Adding a component later

Components left out at setup can be added with any update, from a release or
from the installation itself:

```sh
sudo bash /opt/sonoscdplayer/scripts/update.sh --add web      # web client
sudo bash /opt/sonoscdplayer/scripts/update.sh --add sensor   # light sensor
```

- `--add web` installs and starts the web client with port 80, display
  keep/restore and the avahi announcement; it is then at
  `http://<host name>.local/`.
- `--add sensor` builds and installs the APDS9306 light sensor service,
  turns on automatic display and LED brightness in `player.toml` (the
  previous file is kept as `player.toml.bak-<time>`) and enables I2C if
  needed. If I2C was off, restart afterwards; the sensor starts then.
  Without a sensor, display and LEDs use the fixed `[display] contrast`
  and `[led_outputs] brightness`.

Both options can be combined; `--dry-run` shows what would be added.

## Updating a legacy checkout

The following historical instructions apply only to devices whose services
still run directly from a Git checkout outside `/opt/sonoscdplayer`.

For legacy checkouts, an update is a git update plus a restart. Do it while
nothing is playing.

```sh
cd <repository>
OLD=$(git rev-parse --short HEAD)
git fetch --tags && git checkout v<number>      # or: git pull on main
python3 -m pytest
git diff --stat $OLD..HEAD -- systemd tools/render_runtime_units.py \
    src/native/apds9306 config requirements.txt
```

The last command shows what needs more than a restart:

| Changed | Then |
|---|---|
| `systemd/` or `tools/render_runtime_units.py` | Render the units again and install them (see [Configuration](CONFIGURATION.md)) |
| `src/native/apds9306/…` | Rebuild the sensor service: `make service && sudo make install` in its `service/` directory |
| `requirements.txt` | Install the Python packages again: `<venv>/bin/python -m pip install -r requirements.txt` (the virtual environment created by `scripts/setup.sh`) |
| `config/*.example.toml` | Compare with `/etc/sonoscdplayer/*.toml`; new options have defaults, so this is only needed to use them |

Then restart the services and check the version:

```sh
sudo systemctl restart sonoscdplayer-player sonoscdplayer-led sonoscdplayer-oled sonoscdplayer-buttons sonoscdplayer-web
(cd src && python3 -m sonoscdplayer.system.version)
```

### Updating to 0.9.0

Coming from a checkout before 0.9.0, all three extra steps are needed once:

1. Render the units again and install them, including the new
   `sonoscdplayer-web.service`; enable it with
   `sudo systemctl enable --now sonoscdplayer-web`.
2. Install the Python packages from `requirements.txt`.
3. Compare the configuration with the examples. New and optional:
   `[display]` (only needed for the SSD1351), `[metadata.gnudb]` (locked
   until GnuDB confirms the registration). `python3 tools/configure.py` shows and checks all settings.

The web client is then at `http://<device>:8081/` in the local network.

**Back to the previous version:** `git checkout <previous tag or $OLD>`,
undo the extra steps from the table if any were needed, restart the
services.
