# Logs

All SonosCDPlayer services write their messages to the systemd journal;
there are no separate log files.

## Support details (Settings, About)

When asking for help, start with the device's own summary:

- **Web client, Settings, About:** version and Git state, Raspberry Pi model,
  operating system and kernel, CPU temperature, power supply (under-voltage),
  memory, SD card, clock synchronization, IP addresses, Wi-Fi signal, whether
  MusicBrainz is reachable, the CD drive (name, firmware, device, USB ID),
  the inserted CD, the player's state and last error, the main settings and
  the pins in use. **Copy for support** puts all of it as text on the
  clipboard; **Download log** saves the last 500 lines of the SonosCDPlayer
  services.
- **Device menu, Settings, About:** a short selection (version, IP address,
  model, drive, temperature and power supply, services); turn the encoder
  for the second page, press to go back.

Left out on purpose, because these details are passed on: names and IDs of
Sonos speakers, the household, Wi-Fi names, user names and home paths. The
log download replaces speaker and household IDs and home paths, but speaker
names can still appear in it: look through it before passing it on. The web
service reads the journal through the `systemd-journal` group
(`SupplementaryGroups` in its unit).

## Reading the log

```bash
journalctl -u 'sonoscdplayer-*' -b            # all services since this start
journalctl -u sonoscdplayer-player.service -f # the player, live
journalctl -u 'sonoscdplayer-*' -b -1         # the start before (after a restart or crash)
journalctl --list-boots                       # which starts are kept
```

`-b -1` only works when the log is kept on the SD card (below).

## Kept on the SD card

Raspberry Pi OS keeps the journal in RAM only: after a restart, a crash or
a power cut, everything written before is gone, and with it the clue to
what went wrong. SonosCDPlayer therefore keeps the journal on the SD card by
default, limited in size so the card does not fill up:

```toml
# /etc/sonoscdplayer/player.toml
[service]
persistent_log = true          # false = RAM only, as Raspberry Pi OS does
persistent_log_max_mib = 50    # 10..1000 MiB; the oldest entries go first
```

setup applies it, and `sudo bash /opt/sonoscdplayer/scripts/update.sh`
applies a change. They write
`/etc/systemd/journald.conf.d/60-sonoscdplayer.conf` (with `false` the file
is removed) and restart the journal service; what was logged so far is kept.
The setting covers the whole system journal, not only SonosCDPlayer.

The journal writes in batches, so it adds little wear to the SD card. Check
the space it uses with `journalctl --disk-usage`.
