#!/usr/bin/env python3
"""Keep the case fan line in the Raspberry Pi config.txt in line with player.toml.

The kernel's ``gpio-fan`` overlay switches the fan by the CPU temperature;
it needs one line in config.txt, written here into its own marked block:

    # BEGIN sonoscdplayer fan: managed by tools/fan_config.py, do not edit
    [all]
    dtoverlay=gpio-fan,gpiopin=16,temp=55000,hyst=10000
    # END sonoscdplayer fan

Without an enabled ``[fan]`` the block is removed. The same line found
elsewhere is moved into the block; another gpio-fan line is reported and
nothing is changed, so a manual setup is never overridden. A fan pin that
another configured part already uses is refused. The firmware reads
config.txt only at start: a change takes effect after a restart.

Usage:
  fan_config.py [--player-config P] [--interface-config I] [--config-txt C] [--apply]
Exit codes: 0 done (prints "changed" or "unchanged"), 2 invalid settings,
3 conflict (nothing changed).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from sonoscdplayer.hardware.fan import fan_config  # noqa: E402
from tools.display_preflight import I2C1, SPI0, _mapped_pins, read_interface  # noqa: E402

BEGIN = '# BEGIN sonoscdplayer fan: managed by tools/fan_config.py, do not edit'
END = '# END sonoscdplayer fan'
FAN_LINE = re.compile(r'^\s*dtoverlay\s*=\s*gpio-fan\b')


class ConflictError(ValueError):
    pass


def pin_problems(player, interface):
    """Why the configured fan pin cannot be used (empty when it can or no fan)."""
    fan = fan_config(player)
    if not fan.enabled:
        return []
    problems = []
    if fan.pin in SPI0:
        problems.append(f'BCM{fan.pin} belongs to SPI0 (display)')
    if fan.pin in I2C1:
        problems.append(f'BCM{fan.pin} belongs to I2C1 (light sensor)')
    display = player.get('display', {}) if isinstance(player.get('display', {}), dict) else {}
    for key, default in (('dc_pin', 25), ('rst_pin', 24), ('backlight_pin', -1)):
        if display.get(key, default) == fan.pin:
            problems.append(f'BCM{fan.pin} is the display {key}')
    pins, _ = _mapped_pins(player, interface)
    others = [owner for owner in pins.get(fan.pin, []) if owner != 'fan.pin']
    if others:
        problems.append(f'BCM{fan.pin} is already used by ' + ', '.join(others))
    return problems


def update(text, line):
    """config.txt text with the fan block holding ``line`` (none: no block)."""
    kept, conflicts, inside, found = [], [], False, False
    block_position = None
    for config_line in text.splitlines():
        stripped = config_line.strip()
        if stripped == BEGIN:
            if inside:
                raise ConflictError('managed block in config.txt is not closed before next BEGIN')
            inside = found = True
            if block_position is None:
                block_position = len(kept)
            continue
        if stripped == END:
            inside = False
            continue
        if inside:
            continue
        if FAN_LINE.match(config_line):
            if line is not None and stripped == line:
                continue          # identical: moved into the managed block
            if line is not None:
                conflicts.append(stripped)
        kept.append(config_line)
    if inside:
        raise ConflictError('fan block in config.txt is not closed (missing END line)')
    if conflicts:
        raise ConflictError('config.txt already switches a fan differently: ' + '; '.join(conflicts))
    if line is None:
        if not found:
            return text
        while kept and not kept[-1].strip():
            kept.pop()
        return '\n'.join(kept) + '\n' if kept else ''
    block = [BEGIN, '[all]', line, END]
    return with_block_in_place(kept, block, block_position)


def with_block_in_place(kept, block, block_position):
    """config.txt text with ``block`` where the old block was, else at the end.

    An existing block keeps its position. Moving it to the end on every run
    would swap it with the boot block of tools/boot_config.py, which also
    lives at the end, so each update would rewrite config.txt.
    """
    if block_position is not None:
        lines_before_block = kept[:block_position]
        lines_after_block = kept[block_position:]
        while lines_after_block and not lines_after_block[-1].strip():
            lines_after_block.pop()
        return '\n'.join(lines_before_block + block + lines_after_block) + '\n'
    while kept and not kept[-1].strip():
        kept.pop()
    return '\n'.join(kept + [''] + block) + '\n'


def default_config_txt():
    for path in (Path('/boot/firmware/config.txt'), Path('/boot/config.txt')):
        if path.is_file():
            return path
    return Path('/boot/firmware/config.txt')


def write_with_backup(path, text):
    """Replace config.txt atomically; the previous file stays as .sonoscdplayer.bak."""
    shutil.copy2(path, path.with_name(path.name + '.sonoscdplayer.bak'))
    file_descriptor, temporary_path = tempfile.mkstemp(dir=path.parent, prefix='.config.txt.')
    try:
        with os.fdopen(file_descriptor, 'w', encoding='utf-8') as stream:
            stream.write(text)
        shutil.copymode(path, temporary_path)
        os.replace(temporary_path, path)
    except BaseException:
        Path(temporary_path).unlink(missing_ok=True)
        raise


def main(argv=None):
    from sonoscdplayer.system.config_paths import interface_config, player_config
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--player-config', type=Path, default=None)
    parser.add_argument('--interface-config', type=Path, default=None)
    parser.add_argument('--config-txt', type=Path, default=None)
    parser.add_argument('--apply', action='store_true', help='write config.txt (else only report)')
    args = parser.parse_args(argv)
    player_path = args.player_config or player_config()
    config_txt = args.config_txt or default_config_txt()
    try:
        with open(player_path, 'rb') as stream:
            player = tomllib.load(stream)
        fan = fan_config(player)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        print(f'Fan settings invalid: {exc}', file=sys.stderr)
        return 2
    interface, _ = read_interface(args.interface_config or interface_config())
    problems = pin_problems(player, interface)
    if problems:
        print('config.txt NOT changed: fan pin not usable: ' + '; '.join(problems), file=sys.stderr)
        return 3
    if not config_txt.is_file():
        if fan.enabled:
            print(f'config.txt not found ({config_txt}): fan NOT set up', file=sys.stderr)
            return 3
        print('unchanged')
        return 0
    current = config_txt.read_text(encoding='utf-8')
    try:
        new = update(current, fan.overlay_line())
    except ConflictError as exc:
        print('config.txt NOT changed: ' + str(exc), file=sys.stderr)
        print('Remove or correct that line by hand, then run the script again.', file=sys.stderr)
        return 3
    if new == current:
        print('unchanged')
        return 0
    if args.apply:
        write_with_backup(config_txt, new)
    print('changed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
