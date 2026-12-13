# Case fan

In a closed case a small fan keeps the Raspberry Pi cool. SonosCDPlayer
does not run the fan itself: the Raspberry Pi kernel switches it by the CPU
temperature (the `gpio-fan` device tree overlay). The fan therefore works
from boot to power-off, also while the SonosCDPlayer services are stopped
or restarting. SonosCDPlayer only writes the one line the kernel needs into
`config.txt` and checks that the pin is free.

## Turning it on

During setup the hardware review asks for `fan.pin` (`-1` = no fan).
Later, or to change the pin:

```bash
sudo bash /opt/sonoscdplayer/scripts/update.sh --fan 23     # fan on BCM23
sudo bash /opt/sonoscdplayer/scripts/update.sh --fan off
sudo reboot
```

The pin is checked against the display, the LEDs, the buttons, the encoder
and the SPI and I2C buses; a pin already in use is refused. The firmware
reads `config.txt` only at start, so the fan works after the restart.

## Settings

In `/etc/sonoscdplayer/player.toml`:

```toml
[fan]
enabled = true
pin = 23
on_celsius = 55     # fan on at this CPU temperature
off_celsius = 45    # and off again below this one
```

The gap between the two temperatures keeps the fan from switching on and
off all the time. In a large case the air warms up slowly, so the fan should
start well before the Pi gets hot; the Raspberry Pi 4 slows itself down
from about 80 °C. Allowed are whole degrees from 30 to 80, `off_celsius`
lower than `on_celsius`.

After editing player.toml by hand, bring `config.txt` in line and restart:

```bash
sudo bash /opt/sonoscdplayer/scripts/update.sh
sudo reboot
```

`update.sh` keeps the fan line up to date on every update.

## In config.txt

The line lives in its own marked block at the end of `config.txt`
(`/boot/firmware/config.txt`):

```
# BEGIN sonoscdplayer fan: managed by tools/fan_config.py, do not edit
[all]
dtoverlay=gpio-fan,gpiopin=23,temp=55000,hyst=10000
# END sonoscdplayer fan
```

The previous `config.txt` is kept as `config.txt.sonoscdplayer.bak`. If
`config.txt` already contains another `gpio-fan` line, nothing is changed
and the update says so: remove or correct that line by hand. Check without
changing anything:

```bash
sudo python3 /opt/sonoscdplayer/tools/fan_config.py
```

## Checking that it works

```bash
vcgencmd measure_temp                                  # CPU temperature
grep . /sys/class/thermal/cooling_device*/type         # one of them: gpio-fan
grep . /sys/class/thermal/cooling_device*/cur_state    # its value: 1 = on, 0 = off
```

To test without waiting, lower `on_celsius` below the current temperature
(for example 35 and 30), run `update.sh`, restart: the fan runs; then set
the values back.
