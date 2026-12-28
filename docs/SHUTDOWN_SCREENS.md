# Shutdown and restart screens

While the player shuts down or restarts, the OLED shows what is happening instead of freezing on the last status screen or going dark:

| Moment | Screen (German / English) | Drawn by |
| --- | --- | --- |
| Services stop | "Wird heruntergefahren…" / "Shutting down…" | Display program, via the optional shutdown-screen service |
| Final stage of a restart | "Wird neu gestartet…" / "Restarting…" | Late-shutdown hook |
| Final stage of a power-off | "Kann jetzt ausgeschaltet werden" / "Safe to unplug now" | Late-shutdown hook |

The start screen ("Wird gestartet…") belongs to the boot setup, see [Configuration](CONFIGURATION.md#boot-setup).

These screens are drawn by small C programs that run after the Python services have stopped. The screens for **every** locale file are built into them; at shutdown they pick the language chosen in the display menu, otherwise the one from `ui.toml` (see [Display languages](I18N.md)).

## How the hand-over works

1. On shutdown and restart the OLED service stops **before** the player, so it never reports a missing player.
2. The optional `sonoscdplayer-oled-shutdown-sentinel.service` tells the OLED service that the system is shutting down. The service then keeps its last picture and leaves the display switched on; on a normal service restart it still switches the display off. The C programs only write the picture and never switch the display on, so without the sentinel the later screens stay dark.
3. The optional `sonoscdplayer-shutdown-screen.service` draws "Wird heruntergefahren…" as soon as the services stop.
4. In the last stage, systemd runs the hook in `/usr/lib/systemd/system-shutdown/`, which draws the restart or power-off screen.

The screens are best effort: if the display cannot be reached, shutdown continues normally. systemd runs the late-shutdown hook immediately before the actual power-off, when the file systems are already unmounted or read-only; measured on the device, the time between "Kann jetzt ausgeschaltet werden" and the Raspberry Pi being off is negligible. A display program built before this screen existed shows "Bitte warten" instead until the next update.

## After a display switch

After `configure.py --apply --display-switch` the shutdown programs are already built for the new display, while the old one is still connected. Until the next start (the marker `/run/sonoscdplayer-display-switch` is set by the switch and removed by keep or restore), the next power-off therefore shows "Displaywechsel" / "Display change" on the old display instead of the normal screens: wait until the Raspberry Pi has shut down completely, then unplug power and connect the new display. The display service draws it — at once when the power-off is chosen in the menu, otherwise when it stops — and keeps it; the C programs draw nothing meanwhile.

## Installation

The pieces come from the repository; run the commands from the repository root. Display pins are taken from `/etc/sonoscdplayer/player.toml`.

```sh
# Display program and late-shutdown hook (a small script that calls the display program)
sh tools/build_shutdown_renderer.sh
sudo install -m 0755 build/shutdown/sonoscdplayer-shutdown-display /usr/local/libexec/
sudo install -m 0755 systemd/sonoscdplayer-final-shutdown-hook \
     /usr/lib/systemd/system-shutdown/sonoscdplayer-final-screen

# Keep the last picture on shutdown, and show "Wird heruntergefahren…" early
sudo install -m 0644 systemd/sonoscdplayer-oled-shutdown-sentinel.service \
     systemd/sonoscdplayer-shutdown-screen.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now sonoscdplayer-oled-shutdown-sentinel.service sonoscdplayer-shutdown-screen.service
```

Instead of the hook script, a statically built hook (`sh tools/build_final_shutdown_hook.sh`, output in `build/shutdown-hook/`) can be installed under the same name; it carries its own copy of the screens.

## Updating

After an update of the texts, the artwork, the display pins or the locale files (for example a new language), rebuild everything that is installed in one step:

```sh
sh tools/install_screens.sh            # --dry-run shows what it would do
```

It updates only what is already installed: the display program and a statically built hook. It also refreshes the boot splash and the early pin settings in `config.txt`. Changing the language in the menu needs no rebuild of the shutdown screens.

## Related documentation

- [Power button](POWER_BUTTON.md): requesting shutdown and restart. The screens do not depend on how the shutdown was started.
- [Display languages](I18N.md): languages and translations, including those of these screens.
- [Configuration](CONFIGURATION.md): configuration files, remembered state and boot setup.
