# Changelog

All notable changes for users of SonosCDPlayer. The version number is in
[`VERSION`](VERSION); how a release is made is described in
[docs/RELEASE.md](docs/RELEASE.md).

## Unreleased

- Power-off: "Kann jetzt ausgeschaltet werden" now stays on the display until
  the power is unplugged. On the reference device (kernel 6.18) the kernel's
  power-off reset the display at once. On power-off the system now stops at the last shutdown
  stage instead (everything written, nothing mounted writable) and waits for
  the power to be unplugged; a restart is unchanged. New:
  `sonoscdplayer-power-off-hold.service` and `/run/initramfs/shutdown`,
  installed with the shutdown screens by `tools/install_screens.sh` (and so
  by the update). See docs/SHUTDOWN_SCREENS.md.
- Power-off: the last screen is "Kann jetzt ausgeschaltet werden" / "Safe to
  unplug now" again (instead of "Bitte warten"), drawn by the late-shutdown
  hook immediately before the power-off, when the file systems are already
  unmounted or read-only. It went missing with the removal of the
  experimental exitrd. The update rebuilds the shutdown programs.
- Update: config.txt is no longer rewritten on every run (message
  "config.txt: case fan line updated" without a fan change). The boot block
  and the fan block both moved themselves to the end of config.txt and so
  swapped places each time; an existing block now keeps its position.
- About page and network status on the 128x128 OLED: values wider than the
  display (e.g. a long drive name) now scroll as a marquee instead of being
  cut off, as on the other displays.
- NEXT and PREVIOUS on the device during playback are no longer undone for a
  moment: right after the jump Sonos may still report the previous track,
  and the player followed it back, so the display jumped back and a NEXT
  pressed then only reached the same track again. The player now waits up
  to 15 s for Sonos to report the new track before it follows Sonos again.
- Development: the code reference is published on GitHub Pages
  (<https://tobiasvogel.github.io/sonoscdplayer/>) and rebuilt from `main` after every push
  whose tests pass.
- Development: the code reference is complete again (100 docstrings added,
  mostly in the library, GnuDB and display code written since 0.9). A test
  now reports a public class, function or method without a docstring, and
  GitHub builds the reference with pdoc on every push.
- Code audit (helper scripts for the case): the SolidCraft scripts in
  3d-model/ speak English like the rest of the project (arguments are now
  "folder" and "file"; their position is unchanged). The print preview
  renderer names its values by content and reports a 3MF file without a
  model element clearly.
- Code audit (tools): clearer names from the project glossary; no change
  in behaviour. tools/config_swap.py keeps its own small socket client
  because it also runs without the installed program.
- Code audit (web package): clearer names from the project glossary.
  The web server talks to the player through the shared socket client
  (one overall time limit per reply) and removes speaker IDs, addresses
  and home paths from a refused command with the shared function. Its
  default state directory comes from the same place as for the other
  services.
- EJECT no longer wakes a sleeping drive first: the tray opens at once,
  without the drive spinning up and without the "drive is starting"
  notice. Every other key still wakes the drive as before. After such an
  eject the drive's idle timer starts anew, so the next CD is detected
  normally.
- The log now shows when the drive is stopped after the idle time
  ("[drive] idle: drive motor stopped"), and why if that fails.
- Code audit (ui package): clearer names from the project glossary
  (e.g. the display model's "screen" instead of "view", "translate"
  instead of "tr"). The display's requests to the player (status,
  standby, speaker selection, disc reset) use the shared socket client,
  with one overall time limit per reply. A refused speaker selection in
  the log now also hides network addresses and home paths, not only
  speaker IDs.
- Code audit (hardware package): clearer names from the project glossary.
  The button service no longer has the old command path with a speaker ID
  file (the --uid-file option is gone; it had only stopped with an error
  for a while). The light sensor service logs in English like the other
  services. Display, LED and button requests to the player use one shared
  socket client.
- Code audit (player package): clearer names from the project glossary,
  metadata requests of the control socket handled one function each, an
  unused drive fallback removed. A refused PLAY shown on the display now
  also hides network addresses and home paths, not only speaker IDs.
- Code audit (audio package): clearer names from the project glossary.
  The track server no longer keeps every finished read of a track until
  playback ends, only those still running. The help text of
  --initial-prebuffer-ms is now in English like the others.
- Code audit (drive package): clearer names from the project glossary;
  no change in behaviour.
- Code audit (metadata package): clearer names from the project glossary.
  MusicBrainz, GnuDB and the Cover Art Archive now get the real program
  version (from VERSION) instead of an outdated "0.1" or "0.9". When a
  metadata change has to wait for another one, the browser now names the
  write that is still pending.
- Code audit (network_setup package): clearer names from the project
  glossary (e.g. NetworkManagerCommands). If NetworkManager cannot rename
  a newly working WLAN profile to its final name, the player now keeps and
  reports the profile under its temporary name and writes a warning to the
  log, instead of silently assuming the rename worked.
- Code audit (sonos package): clearer names from the project glossary
  (e.g. SelectedPlaybackTarget, PlaybackTargetStore); the "speaker not
  found" error no longer contains the speaker's UID. No other change in
  behaviour.
- Code audit (system package): clearer names from the project glossary,
  one shared function that removes speaker IDs, household IDs, addresses
  and home paths (system/private_details.py), named pin defaults on the
  About page with a test that keeps them equal to the hardware defaults.
  Only visible difference: in a player error on the About page a home path
  now ends at a colon or quote, as in the log download.
- The player now also notices a drive that appears after it started
  without one (USB drive detected late at boot, plugged in later, or gone
  for a moment during a power dip right at the start). Before, it showed
  "no drive" until the player service was restarted. Only a single drive
  with a USB serial number is adopted, after it was seen on two polls in a
  row; from then on later disconnects and reconnects are handled like
  before.
- scripts/update.sh first checks whether it has to download packages and,
  if so, whether the package sources and pypi.org can be reached. Without
  internet it now stops with a clear message before anything is changed;
  before, it failed in apt-get or pip, with a release ZIP only after the
  program had already been replaced.
- Display service: an unexpected error while drawing a frame or in a menu
  action is logged (with its traceback the first time, then once a minute)
  and costs only that frame. Before, it ended the service; after five such
  restarts within a minute systemd gave up and the display froze with the
  menu dead. A failing display write still restarts the service.
- WLAN setup: an unexpected error in a setup step (for example the setup
  page cannot open its port) now ends the setup with "could not start the
  hotspot" and switches the hotspot off. Before, the setup could stay in
  "preparing", "scanning" or "connecting" with the hotspot running, and a
  new start was ignored until the player restarted.
- EJECT also takes out a disc that cannot be read or is still loading,
  for example a DVD or a data CD put in by mistake. Before, only a
  readable audio CD came out with the player's button. The safety checks
  stay: the player must be idle, the drive the verified one, and the tray
  must report open afterwards.
- A disc whose table of contents cannot be read (a DVD, a data CD, a badly
  scratched CD) is no longer read every three seconds. The player tries
  again after 10 s, 30 s and 2 min, then waits until the tray is opened or
  STOP is pressed. Before, the drive never rested and every attempt held
  up buttons and the web client for up to 30 s.
- Volume buttons while stopped: after a speaker got a new IP address (for
  example after a router restart) the buttons kept failing until the
  player restarted or the selection changed. A failure now makes the next
  press look for the speakers again.
- About page: a value of an unexpected type in player.toml or in the
  player's reply (for example a display controller that is not text) now
  shows as unknown in its own row instead of failing the whole page.
- About page and "Download log": a byte in the journal or in a command's
  output that is not UTF-8 no longer makes the page or the download fail;
  it shows as a replacement character.
- All services and tools look for the player's control socket at
  /run/sonoscdplayer/control.sock by default (one constant in
  system/config_paths.py). Four programs still defaulted to an old path
  under /tmp, so `python3 -m sonoscdplayer.player.remote status` did not
  find the player without --socket.
- The git commit shows again in the log, the player status and the About
  page when the installation belongs to root and the services run as
  another user (git refused such a checkout as "dubious ownership"; only
  the version number was shown).
- Development: static checks with ruff (`ruff.toml`: errors and likely
  bugs) and a coverage report run in CI. Unused imports and variables,
  two tests that accepted any exception and a needlessly indirect call
  cleaned up; no change in behaviour.
- Slow reading reacts in time: the reader steps down after 2 s without
  data or 5 s of reading below real time (before: 15 s of reading time,
  which on a nearly stalled drive took a minute and more, so Sonos still
  ran dry). If reduced correction (`-Y`) is still too slow, the rest of
  the track is read without correction (`-Z`).
- A track that reads slower than playback (full error correction
  re-reading damaged or dirty spots) is read on from the same position
  with reduced error correction (`cdparanoia -Y`), so Sonos no longer runs
  dry and stops after a minute or so. A click is possible at such spots.
- When Sonos gives up on the last track well before its end and jumps back
  to the start of its queue, the player no longer reports the disc as
  played to its end: the track stays selected.
- Settings, About, in the web client and the device menu: support details
  (version and Git state, Raspberry Pi model, OS and kernel, temperature,
  under-voltage, memory, SD card, clock, IP addresses, Wi-Fi signal,
  MusicBrainz reachable, CD drive and USB ID, inserted CD, player state,
  main settings and pins). The web client copies them as text and
  downloads the last 500 log lines of the services (speaker IDs replaced).
  No speaker names, Wi-Fi names or user names. See docs/LOGS.md.
- Display switch (`configure.py --apply --display-switch`): no longer stops
  with "unknown configuration change". The switch now compares with the
  present `[display]` values including defaults, so settings missing from
  an older player.toml (such as `backlight_pin`) can be set.
- Case fan: turning it on (setup hardware review or `update.sh --fan PIN`)
  also writes `on_celsius` and `off_celsius` with their defaults (55 / 45)
  if player.toml has no such lines, as in configurations from before the
  fan existed. Values already set are kept.
- CD-TEXT interrupted by PLAY is read later: once the player has been
  stopped and idle for 5 s (never waking a sleeping drive), the player
  reads it and looks the CD up again, so the CD-TEXT names replace the
  ones found without it. EJECT still drops the read.
- Character LCDs 16x2 and 20x4 (HD44780 on a PCF8574 I2C backpack) as the
  player's display: `controller = "hd44780_16x2"` or `"hd44780_20x4"` with
  `i2c_address` (usually 0x27 or 0x3F). Player status, menus, volume and
  notices as text; umlauts and symbols from the LCD's own character memory;
  shutdown texts; no boot splash. `[display] interface` now follows the
  controller (`spi`, or `i2c` for the character LCDs). Preview with
  `tools/character_display_preview.py`. See docs/HD44780.md.
- Round 240x240 color display (Waveshare 1.28" LCD, SKU 19192, GC9A01) as
  the player's display: `controller = "gc9a01"` with `backlight_pin`. Own
  round layout following the design reference (cover, progress ring,
  centered menus with a highlighted row, footer band, volume ring, drawn
  notice symbols), dimmable backlight, shutdown screens laid out for the
  circle; no firmware boot splash. Preview with
  `tools/round_display_preview.py`. Driver setup still to be confirmed on
  the module. See docs/GC9A01.md.
- SH1107 and ST7735S: the volume overlay and the network status are shown
  as their own screens; before, they appeared as the player status
  ("CD --", "No disc").
- Start and shutdown screens for SH1107 and ST7735S: shutdown programs
  (src/native/shutdown/backends/sh1107.c, st7735s.c) and, for the SH1107,
  the firmware boot splash. The SH1107 shows a smaller icon above the text
  on 128x64; the ST7735S shows the 128x128 screen centered on 160x128. The
  ST7735S has no firmware boot splash yet.
- ST7735S backlight dimming: `contrast` and automatic brightness dim the
  backlight. `[display] backlight_control` = `auto` (default: hardware PWM
  on BCM12/13/18/19, otherwise software PWM), `software_pwm`,
  `hardware_pwm` (kernel sysfs PWM; setup writes the pwm overlay) or
  `switch` (on/off only). Usable for later LCD panels as well
  (hardware/displays/backlight.py).
- SH1107 (128x64 monochrome) and ST7735S (160x128 color) can be the player's
  display: status, menus, notices and standby, drawn in landscape from the
  same screens as on the 128x128 displays. Choose them in `[display]`
  (`rotation` 90 or 270; ST7735S also `backlight_pin`, usually 9, for which
  setup writes `dtoverlay=spi0-1cs,no_miso`). Where a display has no boot
  splash or shutdown screens, setup leaves them out and disables shutdown
  programs built for another display. See docs/DISPLAY_CONFIGURATION.md.
- The system log (journal) is kept on the SD card by default, limited to
  50 MiB, so messages from before a restart or crash can be read
  (`journalctl -b -1`). `[service] persistent_log = false` keeps it in RAM
  only as before; `persistent_log_max_mib` sets the limit. setup and
  update.sh apply it. See docs/LOGS.md.
- The player's EJECT button is optional (`eject = -1` in interface.toml):
  when the drive's own eject button is within reach, that button can be the
  speaker button instead (`speaker_select = <former EJECT pin>`). See
  docs/ADDING_INPUTS.md.
- Removed the e-paper reference profile; the evaluated module is not
  suitable (docs/DISPLAYS.md).
- PLAY starts a little sooner: the stream server takes over the table of
  contents the player has just checked on the drive instead of reading it
  a second time (`cdparanoia -Q`). The journal says "TOC from the player,
  checked before PLAY".
- Case fan: a fan on a GPIO pin (through a transistor) is switched by the
  Raspberry Pi kernel by the CPU temperature (`gpio-fan` overlay), from boot
  to power-off and independent of the services. `[fan]` in player.toml
  (on at 55 °C, off below 45 °C by default); setup asks for the pin in the
  hardware review, `update.sh --fan PIN|off` turns it on or off later.
  `tools/fan_config.py` keeps the config.txt line in line with player.toml;
  the pin is checked against all other pins. See docs/FAN.md.
- Display themes: the colors of the display screens come from a theme file
  (`[ui] theme` in ui.toml, also in `tools/configure.py`). Built in:
  `default` (unchanged look), `blue` and `high-contrast`; own themes go to
  /etc/sonoscdplayer/themes/<name>.toml and keep across updates. Missing
  colors are taken from the default theme; a broken or unknown theme falls
  back to it. `tools/theme_preview.py` draws every theme as one page with
  the same layout and example data (colors, eight screens in color and as
  grayscale; English by default) to compare themes. See docs/THEMES.md.
- Display: crisp text (without antialiasing) no longer shows gaps inside
  words such as "W iedergabe"; glyphs are placed on whole pixels.
- German: "Titel" throughout instead of "Track" ("16 Titel", "Titel 5",
  "Titelname", "Titelinterpret"), on the display and in the web client.
- `tools/display_snapshot.py` saves what the display shows as a PNG
  (the display service writes its last picture on SIGUSR1).
- Display, stopped: a long track title wraps into the line below (where the
  time would run during playback) instead of being cut off after one line;
  two lines at most, then an ellipsis.
- Start buffer: while idle the player reads the start of the selected track
  into RAM (`[audio_startup] start_buffer`, `start_buffer_seconds = 20`), so
  PLAY starts within about two seconds instead of ten or more. It fills after
  a CD was read, after STOP and 2.5 s after a track change; every control
  action interrupts it, and without a complete buffer PLAY starts as before.
  Setup asks (recommended); off in existing installations until switched on
  in `tools/configure.py`. See docs/START_BUFFER.md.
- `tools/measure_drive_start.py` measures how long the drive needs from
  standby to the first audio and how much audio a start buffer would have to
  hold (see docs/DRIVE_CHECK.md). The player logs one `[play-timing]` line
  per start: when the audio was ready, when Sonos was told to play and when
  it played.
- The playback time on the display counts on once per second instead of
  jumping by two or three seconds: between two position reads of the speaker
  (every two seconds) the display counts from the last read, at most three
  seconds beyond it and never past the track length.
- Standby: after `[standby] idle_minutes` (default 5) without a key press
  while nothing plays, or with Standby in the POWER menu, the display is
  switched off and the power LED glows at `[led_outputs] standby_brightness`
  (network LED off). Any key, a CD, playback or an error wakes it; the first
  turn or short press only wakes the display.
- Port 80: the forwarding is loaded again when nftables.service is restarted
  or reloaded (its /etc/nftables.conf flushes the whole ruleset), and
  stopping no longer fails if the table is already gone.
- `scripts/update.sh --add web` and `--add sensor` add the web client or the
  light sensor service (with automatic brightness and I2C) to an existing
  installation.
- Display switch: the power-off after `configure.py --apply --display-switch`
  shows "Display change" on the old display once (wait for the shutdown,
  unplug, connect the new display) instead of the normal shutdown screen.
- Cleanup: removed the experimental exitrd ("safe to unplug" screen after
  unmounting) with its tools, unit and `[service] experimental_safe_screen`;
  removed `tools/apply_display_config.py` (use `tools/install_screens.sh` and
  a restart of the display service, or the display switch), the read-only
  display reports (`tools/display_inventory.py`, `configure.py
  --display-report/--display-preflight/--backlight-pin`) and unused
  developer tools. Setup: `--yes` replaces `--confirm-apply` and
  `--confirm-hardware`; `--venv` is gone (the venv is always
  `/opt/sonoscdplayer/.venv`), and so is `install_runtime_services.py
  --web-only`, which added the web client to a 0.9 installation.
- PLAY removes queue entries that an earlier session of this player left in
  the Sonos queue (for example after a network failure). The Sonos app does
  not list these entries, so they could not be removed there. Only entries
  with this player's own stream address are touched.
- The tests run automatically on GitHub for every push and pull request
  (Python 3.11 and 3.13).
- The web client is also reachable on port 80: setup installs an nftables
  rule that forwards port 80 to 8081 (not on the WLAN setup hotspot, whose
  setup page keeps port 80) and announces the web client by zeroconf. Setup
  offers to rename the Pi to `sonoscdplayer`, so the web client opens at
  `http://sonoscdplayer.local/`. nftables and avahi-daemon are added to the
  installed packages.
- Setup asks first whether to install everything (suggested for a new
  device); otherwise every component is asked separately, and every
  suggestion is "yes". The choices are shown as one summary, followed by a
  single yes/no confirmation instead of typing APPLY. The hardware review
  shows display, LEDs, buttons, encoder and electrical settings in groups and
  asks once whether the wiring is correct (yes, edit, cancel) instead of
  asking for HARDWARE. Headings, questions and the summary are coloured in a
  terminal (`--color always|never` overrides the detection).
- Updates: `sudo bash <new software>/scripts/update.sh` replaces the program
  in `/opt/sonoscdplayer` from an unpacked release ZIP and brings packages,
  Python packages, services, polkit rules, sensor helpers and screens up to
  date, then restarts the services. Which components are installed is read
  from the installed files; configuration and CD library are kept. Run from
  the installation itself (for example after `git pull` in a Git checkout),
  it only does the second part. `--dry-run` shows the plan.
- STOP always gets the player out of an error, so it never needs a reboot:
  the player releases its own stream and group (a group that is no longer
  provably its own is only forgotten, Sonos is left as it is), drops the
  speaker selection after a Sonos error and reads the CD again. Pressing STOP
  again within 30 seconds while the error persists, or while the player does
  not answer, restarts the player service; a polkit rule allows exactly this
  restart. The player service now also restarts after a crash (at most three
  times in five minutes).
- The CD library can be exported as one ZIP file and imported again in the
  web client (Settings, CD library, *Back up and transfer*): stored CDs,
  chosen releases, manual corrections and covers. On import, CDs in the file
  replace the same CDs on the device; other CDs stay unchanged.
- Changing the display on an installed device: `tools/configure.py --apply
  --display-switch` checks the pins, keeps the previous configuration and
  rebuilds the boot and shutdown screens for the new display. If the new
  display stays dark after rewiring, the web client (Settings, Display) or
  `--display-restore` puts the previous configuration back and powers off;
  `--display-keep` or the web client confirms the new one. See
  [docs/DISPLAY_CONFIGURATION.md](docs/DISPLAY_CONFIGURATION.md).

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
