#!/usr/bin/env python3
"""Keep the SonosCDPlayer lines in the Raspberry Pi config.txt up to date.

The firmware sets these pins before Linux starts, from player.toml:
  power LED on (``op,dh``), connection LED off (``op,dl``), and the OLED
  RESET line high (``op,dh``, SPI displays only) so that the boot splash
  can talk to the controller; plus ``splash_screen=`` for the firmware boot splash, and
  ``dtoverlay=spi0-1cs,no_miso`` when the display backlight uses BCM9 (SPI
  MISO, which the display never reads).

The lines live in one marked block (under ``[all]``), added at the end of
config.txt. An existing block keeps its position, so this block and the fan
block of tools/fan_config.py do not swap places (and rewrite config.txt) on
every update.
Identical lines found elsewhere are moved into the block; a different setting
for one of these pins (or another splash_screen) is reported and nothing is
changed, so a manual setup is never silently overridden.

Usage:
  boot_config.py --player-config P --config-txt C [--splash NAME] --output NEW
Exit codes: 0 written to --output (also when unchanged, see stdout), 3 conflict.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

BEGIN = '# BEGIN sonoscdplayer: managed by tools/install_screens.sh, do not edit'
END = '# END sonoscdplayer'
GPIO_LINE = re.compile(r'^\s*gpio\s*=\s*([0-9,\-\s]+?)\s*=')
SPLASH_LINE = re.compile(r'^\s*splash_screen\s*=')
SPLASH_NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
SPI_OVERLAY_LINE = re.compile(r'^\s*dtoverlay\s*=\s*spi0-')
PWM_OVERLAY_LINE = re.compile(r'^\s*dtoverlay\s*=\s*pwm(-2chan)?\b')
# Frees BCM9 (MISO) and BCM7 (CE1) of SPI0 for other use, e.g. a backlight.
SPI_WITHOUT_MISO = 'dtoverlay=spi0-1cs,no_miso'


class ConflictError(ValueError):
    pass


def desired_lines(player_config, splash=None):
    from sonoscdplayer.hardware.displays.pins import load_display_pins
    from sonoscdplayer.hardware.leds.led_service import load_config
    leds = load_config(str(player_config))
    display = load_display_pins(player_config)
    lines = [f'gpio={leds.power_pin}=op,dh',        # power LED on from the start
             f'gpio={leds.connection_pin}=op,dl']   # connection LED off
    if display.interface == 'spi':
        lines.append(f'gpio={display.rst_pin}=op,dh')  # OLED RESET released for the splash
    if display.backlight_pin == 9:
        lines.append(SPI_WITHOUT_MISO)              # BCM9 drives the backlight
    if display.backlight_pin != -1:
        from sonoscdplayer.hardware.displays.backlight import (hardware_pwm_overlay,
                                                               resolve_backlight_control)
        if resolve_backlight_control(display.backlight_control,
                                     display.backlight_pin) == 'hardware_pwm':
            lines.append(hardware_pwm_overlay(display.backlight_pin))  # dimmed backlight
    if splash is not None:
        if not SPLASH_NAME.fullmatch(splash):
            raise ValueError('invalid splash file name: ' + splash)
        lines.append(f'splash_screen={splash}')
    return lines


def _pins(spec):
    pins = set()
    for part in spec.replace(' ', '').split(','):
        if '-' in part:
            first, last = part.split('-', 1)
            pins.update(range(int(first), int(last) + 1))
        elif part:
            pins.add(int(part))
    return pins


def update(text, lines):
    """Return config.txt text with exactly one managed block holding lines."""
    ours = set()
    for line in lines:
        match = GPIO_LINE.match(line)
        if match:
            ours |= _pins(match.group(1))
    kept, conflicts, inside = [], [], False
    block_position = None
    for config_line in text.splitlines():
        stripped = config_line.strip()
        if stripped == BEGIN:
            if inside:
                raise ConflictError('managed block in config.txt is not closed before next BEGIN')
            inside = True
            if block_position is None:
                block_position = len(kept)
            continue
        if stripped == END:
            inside = False
            continue
        if inside:
            continue
        match = GPIO_LINE.match(config_line)
        touches = ((match and _pins(match.group(1)) & ours)
                   or (SPLASH_LINE.match(config_line) and any(SPLASH_LINE.match(managed_line) for managed_line in lines))
                   or (SPI_OVERLAY_LINE.match(config_line) and SPI_WITHOUT_MISO in lines)
                   or (PWM_OVERLAY_LINE.match(config_line) and any(PWM_OVERLAY_LINE.match(managed_line) for managed_line in lines)))
        if touches and not stripped.startswith('#'):
            if stripped not in lines and not (stripped == 'splash_screen=ssd1327.bin' and 'splash_screen=display.bin' in lines):
                conflicts.append(stripped)
            continue  # identical: moved into the managed block
        kept.append(config_line)
    if inside:
        raise ConflictError('managed block in config.txt is not closed (missing END line)')
    if conflicts:
        raise ConflictError('config.txt sets these differently: ' + '; '.join(conflicts))
    block = [BEGIN, '[all]', *lines, END]
    if block_position is not None:
        # An existing block keeps its position (see the module docstring).
        lines_before_block = kept[:block_position]
        lines_after_block = kept[block_position:]
        while lines_after_block and not lines_after_block[-1].strip():
            lines_after_block.pop()
        return '\n'.join(lines_before_block + block + lines_after_block) + '\n'
    while kept and not kept[-1].strip():
        kept.pop()
    return '\n'.join(kept + [''] + block) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--player-config', type=Path, required=True)
    parser.add_argument('--config-txt', type=Path, required=True)
    parser.add_argument('--splash', default=None, help='firmware splash file name in the boot folder')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    current = args.config_txt.read_text(encoding='utf-8')
    try:
        new = update(current, desired_lines(args.player_config, args.splash))
    except ConflictError as exc:
        print('config.txt NOT changed: ' + str(exc), file=sys.stderr)
        print('Remove or correct those lines by hand, then run the script again.', file=sys.stderr)
        return 3
    args.output.write_text(new, encoding='utf-8')
    print('unchanged' if new == current else 'changed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
