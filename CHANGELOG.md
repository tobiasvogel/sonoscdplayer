# Changelog

All notable changes for users of SonosCDPlayer. The version number is in
[`VERSION`](VERSION); how a release is made is described in
[docs/RELEASE.md](docs/RELEASE.md).

## Unreleased

- `3d-model/solidcraft_export.py` also takes single `.sc` files (and several
  files or folders at once); each JSON is saved next to its `.sc` file.
- Assembly manual: new workflow *assembly manual* (run by hand in GitHub
  Actions) checks the sources in `docs/assembly`, runs its build tests and
  builds the PDFs of all languages as a downloadable artifact. The build tests
  use a valid 1×1 PNG fixture (Typst 0.14 rejected the old one). The source
  check no longer needs the original drafts (`source` and page in
  `steps.yaml` suffice), and an image in `assets/` may link to a file
  elsewhere in the repository, such as the logo in `docs/`.
- GnuDB stays locked until GnuDB confirms SonosCDPlayer for automated
  queries: `[metadata.gnudb] enabled` has no effect (the player logs that it
  is ignored), `tools/configure.py` no longer offers the switch and every
  GnuDB request refuses. The code stays in place and is tested.
- Roadmap updated for 1.0 ([docs/ROADMAP-TODO.md](docs/ROADMAP-TODO.md)).
- Release notes 0.10.0: the round GC9A01 display is confirmed on the module;
  removed from the known limitations.

## 0.10.0 – 2026-12-28

Prepares 1.0. New displays (character LCDs, round 240×240, SH1107 and
ST7735S), a start buffer for faster PLAY, a case fan, display themes and
standby, the power-off screen that stays until the power is unplugged, an
update script for installed devices, and a code audit of every package with
the fixes it brought.

### Upgrading from 0.9.0

- Unpack the release ZIP on the device and run
  `sudo bash SonosCDPlayer-v0.10.0-software/scripts/update.sh` while nothing
  is playing (`--dry-run` shows the plan); see [docs/RELEASE.md](docs/RELEASE.md).
  It keeps the system log on the SD card (`[service] persistent_log`),
  updates the boot and shutdown screens and, with shutdown screens
  installed, adds the new unit `sonoscdplayer-power-off-hold.service`.
- The start buffer stays off in existing installations until it is switched
  on in `tools/configure.py` (see [docs/START_BUFFER.md](docs/START_BUFFER.md)).
- Removed options: `[service] experimental_safe_screen` (the exitrd is gone,
  see *Removed*); setup `--confirm-apply`, `--confirm-hardware` (now `--yes`)
  and `--venv`; `install_runtime_services.py --web-only`; the button service's
  `--uid-file`.

### New

- **Power-off screen**: "Kann jetzt ausgeschaltet werden" / "Safe to unplug
  now" is the last screen of a power-off again and stays until the power is
  unplugged. On the reference device (kernel 6.18) the kernel's own
  power-off reset the display at once, so on power-off the system now stops
  at the last shutdown stage instead (everything written, nothing mounted
  writable): `sonoscdplayer-power-off-hold.service` places a small program at
  `/run/initramfs/shutdown`, which keeps the hardware watchdog fed until the
  power is unplugged. A restart is unchanged. See
  [docs/SHUTDOWN_SCREENS.md](docs/SHUTDOWN_SCREENS.md).
- **Start buffer**: while idle the player reads the start of the selected
  track into RAM (`[audio_startup] start_buffer`, `start_buffer_seconds = 20`),
  so PLAY starts within about two seconds instead of ten or more. It fills
  after a CD was read, after STOP and 2.5 s after a track change; every
  control action interrupts it, and without a complete buffer PLAY starts as
  before. `tools/measure_drive_start.py` measures how much a drive needs (see
  [docs/DRIVE_CHECK.md](docs/DRIVE_CHECK.md)); the player logs one
  `[play-timing]` line per start.
- **Displays**:
  - Character LCDs 16×2 and 20×4 (HD44780 on a PCF8574 I²C backpack):
    `controller = "hd44780_16x2"` or `"hd44780_20x4"` with `i2c_address`;
    status, menus, volume and notices as text, umlauts from the LCD's own
    character memory, shutdown texts, no boot splash. `[display] interface`
    follows the controller. See [docs/HD44780.md](docs/HD44780.md).
  - Round 240×240 colour display (Waveshare 1.28", GC9A01): own round layout
    (cover, progress ring, centred menus, volume ring, notice symbols),
    dimmable backlight, shutdown screens for the circle, no firmware boot
    splash. See [docs/GC9A01.md](docs/GC9A01.md).
  - SH1107 (128×64) and ST7735S (160×128) as the player's display, in
    landscape, with start and shutdown screens (firmware boot splash for the
    SH1107 only). ST7735S backlight dimming through `[display]
    backlight_control` (`auto`, `software_pwm`, `hardware_pwm`, `switch`).
    See [docs/DISPLAY_CONFIGURATION.md](docs/DISPLAY_CONFIGURATION.md).
  - Changing the display on an installed device: `tools/configure.py --apply
    --display-switch` checks the pins, keeps the previous configuration and
    rebuilds the screens; the next power-off shows "Display change" on the
    old display. `--display-restore` or the web client puts the previous
    configuration back, `--display-keep` confirms the new one.
  - Display themes (`[ui] theme`): `default`, `blue`, `high-contrast`, own
    themes in `/etc/sonoscdplayer/themes/`; `tools/theme_preview.py`
    compares them. See [docs/THEMES.md](docs/THEMES.md).
  - Standby: after `[standby] idle_minutes` (default 5) without a key while
    nothing plays, or with Standby in the POWER menu, the display switches
    off and the power LED dims; any key, a CD, playback or an error wakes it.
  - `tools/display_snapshot.py` saves what the display shows as a PNG.
- **Case fan** on a GPIO pin, switched by the kernel by CPU temperature
  (`gpio-fan` overlay) from boot to power-off: `[fan]` in player.toml (on at
  55 °C, off below 45 °C), asked in setup, `update.sh --fan PIN|off` later.
  See [docs/FAN.md](docs/FAN.md).
- **Updates**: `scripts/update.sh` replaces the program in
  `/opt/sonoscdplayer` from an unpacked release ZIP and brings packages,
  Python packages, services, polkit rules, sensor helpers and screens up to
  date; configuration and CD library are kept. It first checks that package
  sources and pypi.org can be reached. `--add web` and `--add sensor` add a
  component later.
- **Setup**: one question whether to install everything, a single summary
  with one yes/no confirmation, a grouped hardware review and coloured
  output (`--color always|never`). It offers to rename the Pi to
  `sonoscdplayer`.
- **Web client**:
  - Also on port 80 (nftables forwarding to 8081, not on the setup hotspot)
    and announced by zeroconf: `http://sonoscdplayer.local/`.
  - Export and import of the CD library as one ZIP file (Settings, CD
    library, *Back up and transfer*).
  - Settings, About (also in the device menu): support details such as
    version, Raspberry Pi model, OS, temperature, under-voltage, network,
    drive and player state; copy as text and download the last 500 log
    lines (speaker IDs replaced). See [docs/LOGS.md](docs/LOGS.md).
- **STOP always leaves an error**: the player releases its own stream and
  group, drops the speaker selection after a Sonos error and reads the CD
  again; STOP again within 30 s while the error persists restarts the player
  service (allowed by a polkit rule). The player service restarts after a
  crash (at most three times in five minutes).
- **Reading**: CD-TEXT that PLAY interrupted is read later, once the player
  is stopped and idle (never waking a sleeping drive). Slow reading reacts
  within seconds: reduced error correction (`-Y`), then none (`-Z`) for the
  rest of the track, so Sonos no longer runs dry.
- The system log is kept on the SD card by default (50 MiB,
  `[service] persistent_log`, `persistent_log_max_mib`), so `journalctl -b -1`
  shows the previous start.
- The player's EJECT button is optional (`eject = -1`), so its pin can be the
  speaker button. See [docs/ADDING_INPUTS.md](docs/ADDING_INPUTS.md).
- The player notices a drive that appears after it started (late USB
  detection, plugged in later, power dip at the start).
- PLAY removes queue entries an earlier session of this player left in the
  Sonos queue; only entries with this player's own stream address.

### Changed

- EJECT no longer wakes a sleeping drive first: the tray opens at once.
  It also takes out a disc that cannot be read or is still loading (a DVD or
  data CD by mistake).
- A disc whose table of contents cannot be read is tried again after 10 s,
  30 s and 2 min, then only after the tray was opened or STOP was pressed.
- PLAY starts a little sooner: the stream server takes the table of contents
  the player has just checked instead of reading it again.
- Display: the playback time counts on once per second; a long title wraps
  into a second line when stopped; long values on the About and network
  pages of the 128×128 OLED scroll; crisp text no longer shows gaps inside
  words.
- German: "Titel" throughout instead of "Track".
- The log shows when the drive is stopped after the idle time.
- MusicBrainz, GnuDB and the Cover Art Archive get the real program version.

### Fixes

- NEXT and PREVIOUS during playback are no longer undone for a moment by a
  late track report from Sonos.
- Start buffer: a cancelled fill could leave the previous track's key on new
  audio, and a control action could wait for a fill that had not started;
  after an unconfirmed motor STOP it no longer reads the drive.
- The first PLAY checks that the selected queue entry is still this
  player's before starting it.
- The track server finishes a read and wakes waiting readers when the drive
  lock cannot be opened, instead of letting them run into a timeout.
- Requests to the player are sent in UTF-8 again, so long edits with
  umlauts or other non-ASCII text no longer exceed the request limit; full
  CDs with many long names no longer make the dashboard fail.
- CD library export skips a damaged cover instead of making the whole backup
  unimportable, and refuses a backup too large to import.
- WLAN setup: an error in a setup step, or right after the hotspot started,
  ends the setup and switches the hotspot off.
- Volume buttons while stopped recover after a speaker got a new IP address.
- When Sonos gives up on the last track early, the disc is no longer reported
  as played to its end.
- Display service: an unexpected error in one frame or menu action costs
  only that frame instead of ending the service.
- About page and log download: unexpected values and non-UTF-8 bytes no
  longer make them fail; the git commit shows again when the installation
  belongs to root.
- All services and tools find the control socket at
  `/run/sonoscdplayer/control.sock` by default.
- Update and fan tools: config.txt is no longer rewritten on every update;
  a fan pin used by the display backlight is refused; a damaged managed block
  in config.txt is reported instead of swallowing other lines.
- Display switch no longer stops with "unknown configuration change"; the
  fan writes `on_celsius`/`off_celsius` defaults to older configurations.
- Port 80 forwarding survives a restart or reload of nftables.
- The playback time never shows more than the track length.
- SH1107 and ST7735S show the volume overlay and the network status as their
  own screens.

### Removed

- The experimental exitrd and `[service] experimental_safe_screen`
  (replaced by the power-off screen above), `tools/apply_display_config.py`,
  the read-only display reports and unused developer tools.
- The e-paper reference profile (the evaluated module is unsuitable).
- The button service's old speaker ID file path (`--uid-file`).

### Development

- Code audit of every package: names from the project glossary, one shared
  socket client for all requests to the player, one shared function that
  removes speaker IDs, addresses and home paths, the case helper scripts in
  English.
- Tests run on GitHub for every push and pull request (Python 3.11 and 3.13),
  with ruff and a coverage report; a test reports public code without a
  docstring.
- The code reference is built with pdoc and published on GitHub Pages
  (<https://tobiasvogel.github.io/sonoscdplayer/>) after every push to `main`
  whose tests pass.

### Known limitations

- The ST7735S has no firmware boot splash yet.
- On power-off the Raspberry Pi stays on, idle, until the power is unplugged.
- The web client has no transport buttons (by design: a read-only dashboard
  plus a management area; the command API remains for integrations).

## 0.9.0 – 2026-12-01

First release with a version tag. The device plays audio CDs on Sonos and
is operated with buttons, rotary encoder and display, or from a browser in
the local network.

### Functions

- Plays an audio CD on Sonos speakers in the local network, alone or as a
  group; speaker selection is kept across restarts.
- The whole CD is added as one block to the Sonos queue: the Sonos app
  shows all tracks, skipping in the app works and the player follows; the
  next track is read ahead into RAM. With shuffle/repeat or
  `use_queue = false` each track is set directly.
- Pause and resume continue from RAM where possible.
- Track titles, artists (per track on compilations), album and cover from
  CD-TEXT and MusicBrainz, cached locally.
- 128×128 OLED with menus for speakers, network, language and POWER;
  notices; optional cover. Status LEDs for power and network.
- WLAN setup through a hotspot or directly at the device (network list,
  password entry).
- Player errors can be cleared at the device: STOP clears, PLAY retries;
  a start that never begins playing is given up after 30 s.
- Ambient light sensor (APDS9306) for LED and OLED brightness; the sensor
  service reports missing or stale values instead of old ones.
- Configuration in `/etc/sonoscdplayer/`, systemd units rendered from the
  repository.
- Web client on port 8081 in the local network (own service
  `sonoscdplayer-web`): status of the inserted CD and of the playback,
  transport buttons, editing album, artist and track titles, choosing among
  several MusicBrainz editions, uploading and replacing covers, the stored
  CD library and cover storage, and device, input and system settings.
  Settings changed there are stored in `/var/lib/sonoscdplayer/`, never in
  `/etc`. A small JSON API for own interfaces is described in
  [docs/WEB_CLIENT_API.md](docs/WEB_CLIENT_API.md).
- SSD1351 RGB OLED (128×128) as an alternative to the SSD1327; the display is
  chosen in `[display]` in `player.toml` (see
  [docs/DISPLAY_CONFIGURATION.md](docs/DISPLAY_CONFIGURATION.md)).
- GnuDB as an optional second metadata source after MusicBrainz, off by
  default (`[metadata.gnudb] enabled`); only a single match whose table of
  contents fits the CD is used, and CD-TEXT always comes first. The origin
  of every name (CD-TEXT, MusicBrainz, GnuDB, edited by hand) is stored.
  GnuDB answers only with a valid contact address
  (`[metadata.gnudb] contact_email`).
- Configuration wizard `tools/configure.py` for all three files, with checks
  for GPIO conflicts and a preview of the input settings.

### Known limitations

- Rarely, the first PLAY after a restart of the player service hangs when a
  track other than 1 is selected; only a restart helps. Not reproducible
  since 2026-11-21. Workaround: `[sonos] use_queue = false` in `player.toml`
  (tracks are then set one by one).
- A stop that Sonos reports in the middle of the CD ends the CD playback,
  because the player cannot tell it apart from STOP in the Sonos app.
- The Sonos app shows title, artist and album of the CD, but no cover, and
  it does not list the CD's tracks in its queue view (it hides every entry
  with a plain web address, whatever the format). With another song in the
  queue the app reports that it cannot find the current song. Playback,
  skipping in the app and the cleanup of the queue work. A Sonos music
  service (SMAPI) would avoid this, but on S2 it cannot be run locally.
- GnuDB stays off until SonosCDPlayer is registered with GnuDB for
  automated queries.
- The web client has no login yet and is meant for the local network only;
  do not forward port 8081 to the Internet. Its API is experimental.
- Only SSD1327 and SSD1351 are connected to the player. The SH1107 and
  ST7735S drivers are test programs only; the four-colour e-paper module is
  unsuitable.
- Updating from an earlier checkout needs the systemd units rendered and
  installed again (new web service) and the Python packages from
  `requirements.txt`; see [docs/RELEASE.md](docs/RELEASE.md).

### Changes since the first numbered state (2026-11-18)

- STOP on the device or in the web client selects track 1 again, like on a
  CD player; pressed while already stopped it only does that, without
  waking the drive. A stop reported by Sonos in the middle of the CD keeps
  the track, so PLAY continues there after a glitch.
- NEXT and PREVIOUS during playback (device or web client) go straight to
  the chosen track. Before, Sonos briefly jumped to the first entry of its
  queue and requested it, so the player threw away its read-ahead and read
  the CD twice. The same applies to PLAY when the speaker already plays
  from its queue.
- After the last track of a CD has played out, the track counter returns
  to track 1, so the next PLAY starts the CD from the beginning. A stop in
  the Sonos app earlier in the CD keeps the current track.
- All texts on the display and in the web client come from the language
  files: the Wi-Fi setup and Wi-Fi entry screens of the ST7735S preview had
  their own German and English texts and now use the same wording as the
  OLED; the web client's page title is translated as well.
- NEXT and PREVIOUS on the device react at once while the player is
  stopped: the track number counts up or down immediately, the drive is no
  longer woken for it (only PLAY wakes it and reads the chosen track), and
  presses made in quick succession are no longer lost. During playback the
  buttons behave as before.
- Fixes from a second code audit: the track server's log lines no longer
  pile up in memory during playback; a wrong password for an already saved
  WLAN no longer deletes the working profile; cancelling the WLAN setup in
  the seconds after the phone submitted no longer switches the network; an
  idle group is only split completely if the player remembers it as its own
  playback group (matching speaker names are no proof), otherwise only the
  chosen speakers leave it; the stored playback group is updated after a
  group recovery; a name majority without an album name takes no cover;
  commands that waited behind a slow PLAY are not run late once their
  sender gave up, and at most four may wait.
- Python packages are installed from `requirements.txt` with the tested
  version ranges (SoCo 0.32, Pillow 11).
- A CD is ready as soon as its table of contents is read; CD-TEXT follows in
  the background, and PLAY or EJECT no longer wait for it (they cancel the
  read). On a disc where cd-info hangs this saved 45 s at insertion and up to
  65 s at service start; such a disc is not tried again until it is
  re-inserted after a restart. The drive is detected with the cdparanoia
  TOC query instead of cd-info.
- Editions on MusicBrainz that differ: a name that more than half of them use
  (album, artist, each title) is taken; a field without a majority stays
  empty. The cover comes from an edition with the majority album name.
- CDs whose first track does not start at the very beginning of the disc
  (for example 33 sectors later) are no longer rejected as unreadable.
- A CD taken out with the drive's own eject button is noticed at once: during
  playback the player stops (and releases the group) instead of playing on
  from its buffer into an error; while the drive sleeps, the display shows
  the open tray and the new CD is loaded without a button press. Only the
  drive status is asked for this, which does not spin the drive up.
- A CD swapped with the drive's own eject button while the drive slept no
  longer ends in "drive error" at the next button press: the wake accepts
  the new disc and the player loads it (track 1, CD-TEXT, metadata).
- Stereo pairs and home-theatre sets (soundbar with Sub or surrounds) count
  as one speaker: their hidden bonded speakers no longer make them look
  grouped, which refused them for playback.
- A group left pending after STOP no longer blocks PLAY, EJECT and the
  drive's spin-down when it consists only of the player's own speakers and
  plays nothing: the player releases it right after STOP, and otherwise
  before PLAY or EJECT. Each group release is logged with its outcome.
- A track change of the disc that happens between two reads of the
  regular ownership check no longer ends playback with "exact URI
  mismatch"; the player follows the new track on the next check.
- CDs without CD-TEXT that MusicBrainz lists in several editions now get
  their titles when all editions name album, artist and tracks alike
  (spelling differences such as case or "…" are ignored); the cover comes
  from the first edition that has one. Editions that differ still show
  track numbers only.
- An unreachable or overloaded MusicBrainz is asked again after 2, 10 and
  30 minutes (before: once), and the log shows the reason (e.g. HTTP 503).
- STOP on a group (and the stop at shutdown) releases the group before the
  disc is removed from the Sonos queue. Before, the release could fail,
  and the remaining "group cleanup pending" blocked EJECT and PLAY.
- A speaker chosen on the CD player that sits in an idle Sonos group
  (stopped or paused) is taken out of it on its own; the rest of the group
  stays together. Groups that are playing are never touched. Idle speakers
  (stopped or paused) can be used for CD playback.
- Group changes made in the Sonos app during CD playback now also change
  the speaker selection, and the menu shows them.
- Pressing PLAY shows "Starting playback …" at once (while the drive spins
  up); if the player refuses, the display says why (speaker grouped,
  playing or missing, no speaker selected, CD not ready, drive error).
- The player remembers the speakers of the running playback group in its
  state directory (`playback_group.json`). After a restart or crash, a
  stopped leftover of that group, including speakers added in the Sonos
  app, is split at the next selection or PLAY. When the player leaves a
  group alone, the log says why.
- The menu no longer refuses grouped speakers itself; the player checks
  them live and reports the reason.
- The speakers can be changed in the menu during playback: adding or
  removing speakers keeps the music playing; choosing another main speaker
  restarts the current track there. The playing main speaker stays main
  speaker as long as it is still chosen.
- Changing the group in the Sonos app during CD playback no longer ends it
  with a player error: added or removed speakers become part of the
  playback, and if the app moves the playback to one of the group's
  speakers, the player follows. At the end every speaker of the group is
  released again.
- Playback no longer breaks off at a track change when Sonos asks for the
  next track late: a read-ahead that gave up is read again instead of being
  answered with 409 (Sonos skipped the track).
- When cdparanoia ends without delivering any audio, the track server tries
  again after a short pause and logs cdparanoia's own messages.
- After playback on a group ends, the group is released before the disc is
  removed from the Sonos queue, and a member that Sonos reports late is no
  longer kept in the group.
- A stopped group left behind that consists only of the player's own selected
  speakers is split automatically when speakers are selected or PLAY is
  pressed; other groups are still left alone.
- When the player refuses a speaker selection, the display says why (grouped,
  playing, not found) and the reason is logged; the display service logs a
  status line only when the screen kind or mode changes.
- Developer documentation: [architecture overview](docs/ARCHITECTURE.md),
  [adding a display](docs/ADDING_A_DISPLAY.md) and
  [adding buttons and input modules](docs/ADDING_INPUTS.md).
- Code reference: every public module, class and function is documented;
  `tools/build_api_docs.sh` builds HTML with pdoc.
- The controller's interactive console mode (`player_controller.py` run
  directly) is removed; the player is controlled through the service.
- Unused USB-reconnect modules (`reconnect_observer`, `reconnect_policy`,
  `reconnect_coordinator`) removed; reconnects are handled by
  `drive/usb_identity.py` and `drive/disc_monitor.py` as before.
- The former one-shot test programs `playback_start`, `play_track` and
  `switch_track` are gone; what the player used from them now lives in
  `sonos/speaker_checks.py`, `audio/track_server_process.py`,
  `drive/drive_probe.py` and `player/state.py`, with clearer names and
  English messages.
- Code reorganized into one package, `src/sonoscdplayer/`, by area (audio,
  drive, metadata, sonos, player, ui, hardware, network_setup, system), with
  self-explanatory file names; C code in `src/native/`, images and fonts in
  `src/sonoscdplayer/assets/`; tests in `tests/<area>/`. Services start with
  `python3 -m sonoscdplayer.…`: **render and install the systemd units
  again after updating** (see docs/RELEASE.md).
- CD-TEXT is read with a 45 s limit instead of 15 s; some slim drives need
  about 20 s on a CD with many tracks.
- Drive check: read speed WARN limit 1.25x (was 1.5x); the report names the
  USB adapter id as such. Panasonic/Matshita UJ265 and LG GTC0N added as
  reference drives.
- `tools/check_drive.py` checks whether a CD drive suits the player
  (read speed, spin-down and wake-up, eject, USB reconnect, CD-TEXT) and
  prints a report that can be shared; see `docs/DRIVE_CHECK.md`.
- Log lines are tagged by component (`[player]`, `[service]`, `[disc]`,
  `[drive-wake]`, …) instead of internal milestone names such as `[M0.11d]`.
- Tests run with pytest (`python3 -m pytest`, settings in `pytest.ini`).
- The control socket accepts connections as soon as it appears.
- Drivers, test-pattern diagnostics and renderers for the SH1107 OLED
  (SPI/I2C) and the ST7735S color LCD; not yet connected to the player.
- A request for another track right after PLAY (Sonos loads the first
  queue entry before it seeks to the selected track) no longer stops the
  drive while it spins up.
- The player shows its version in its status reply and logs it at start.
- Settings → Reset CD entry: forgets the inserted CD's stored names and looks
  them up again.
- Cover store limited to 100 MB by default; cover JPEG quality configurable
  in `ui.toml`.
- Each PLAY uses its own stream address (`/session/<id>/track/<n>.wav`).
  Sonos keeps a track's length per address, so after a change of CD it
  showed the times of the previous one. Entries of an earlier session that
  were not removed now answer 404 instead of playing the new CD.
- The track length shown on the display and given to Sonos comes from the
  CD itself first.
- A missing cover is shown as a blank disc.
- After a Sonos or network outage: EJECT and the reading of a new CD no
  longer wait for a pending group cleanup; PLAY from the error state
  releases a verified, stopped leftover group of the player's own speakers;
  slowly reported group changes are waited for without weakening the
  release checks; after a network read failure the player no longer blocks
  on cleaning the Sonos queue.
- The drive also spins down in the error state after the configured delay.
- New coloured logo on the start and shutdown screens; notices have a pure
  black background.
- The player recovers from a damaged settings or cover-settings file
  instead of failing, checks the permissions of its drive lock directory at
  start and corrects them, and starts its control socket even without a
  connected drive.
- A USB drive that disconnects while it is being enumerated is identified
  correctly once it is back.
- 3D-printable enclosure parts added.
