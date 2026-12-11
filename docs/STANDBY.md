# Standby

When nothing happens for a while, the player switches the display off and
dims the LEDs. This protects the display: an OLED ages with every lit pixel and
a still picture burns in, and an LCD backlight wears out. The Raspberry Pi, the
player, the web client and the connection to the Sonos speakers keep running.

## When the player goes to standby

- **Automatically** after `idle_minutes` (default 5) without a key press while
  nothing plays. Paused, stopped and "no CD" count as idle; while a CD plays
  (or playback is starting) the display stays on with the track and the time.
- **By hand** with **Standby** in the POWER menu (short press on POWER). This
  also works while a CD plays.

The display does not go dark while the POWER menu, the shutdown or restart
screen or the Wi-Fi setup is shown.

## What wakes it

- **Any key.** A turn or press of the rotary encoder, a short press on POWER
  or CONNECT only wakes the display, so nothing is chosen by accident.
  PLAY, STOP, next, previous, eject and the volume buttons wake it and act at
  once. Holding POWER (shut down) or CONNECT (network) also acts at once.
- **A CD** is inserted or removed.
- **Playback** starts, for example from the web client, and every other change
  of the player state, such as the end of the CD or an error.

## In standby

- The display is switched off by its controller (RAM and settings are kept,
  so it is back at once).
- The power LED glows at `standby_brightness` (default 0.02, as low as still
  visible), independent of the ambient light; the network LED is off. A
  fault (missing drive, player error) and shutting down are shown as usual.

## Settings

In `player.toml`:

```toml
[standby]
enabled = true
idle_minutes = 5          # 1..240

[led_outputs]
standby_brightness = 0.02 # 0..1
```

`enabled = false` turns standby off completely; the menu entry then does nothing.
Without a `[standby]` section the defaults apply, so an updated player uses
standby too.
The settings can also be changed with `tools/configure.py` (System and services,
LEDs). The player, display and LED services read them at start; restart them
after a change.

For diagnostics: `python3 -m sonoscdplayer.player.remote standby` and `... wake`
(with `--socket` of the installation); `status` shows `"standby": true|false`.
