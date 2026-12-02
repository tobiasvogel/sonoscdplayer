#!/usr/bin/env python3
"""Read-only display change preflight. Never probes hardware or authorizes switching.

The live display service implements SSD1327 and SSD1351. Other candidates are
informational, even if their standalone test-pattern drivers work on hardware.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
import tomllib

CANDIDATES = {
    'ssd1351': ('128x128', 'live RGB OLED runtime', 0),
    'ssd1327': ('128x128', 'current live player runtime', None),
    'st7735s': ('160x128', 'standalone driver only', 270),
    'sh1107': ('128x64', 'standalone driver only', 270),
}
SPI0 = {7, 8, 9, 10, 11}
# Keep I2C1 available for the optional ambient-light sensor.
I2C1 = {2, 3}
REQUIRED_BUTTONS = {'power', 'connect', 'eject', 'previous', 'stop',
                    'playpause', 'skip', 'volume_up', 'volume_dn'}


def read_interface(path: Path):
    """Return parsed document or None plus diagnostic; never assume example pins."""
    try:
        with path.open('rb') as stream:
            return tomllib.load(stream), None
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        return None, f'UNKNOWN: cannot inspect {path}: {exc}'


def _mapped_pins(player: dict, interface: dict | None):
    """Collect configured physical pins; virtual button channels are not GPIOs."""
    pins = {}
    unknown = []

    def append(pin, label):
        if type(pin) is not int or not 0 <= pin <= 27:
            unknown.append(f'invalid BCM value for {label}: {pin!r}')
        else:
            pins.setdefault(pin, []).append(label)

    # These are the LED service's actual defaults, not example wiring.
    leds = player.get('led_outputs', {})
    if not isinstance(leds, dict):
        unknown.append('LED assignments unavailable or invalid in [led_outputs]')
    else:
        for key, default in (('power_pin', 12), ('connection_pin', 13)):
            append(leds.get(key, default), f'led_outputs.{key}')
        if any(type(leds.get(key, default)) is not int or
               leds.get(key, default) not in (12, 13)
               for key, default in (('power_pin', 12), ('connection_pin', 13))):
            unknown.append('LED service requires BCM12 and BCM13')
    if interface is None:
        unknown.append('interface.toml unavailable: button and encoder assignments unknown')
        return pins, unknown
    if not isinstance(interface, dict):
        unknown.append('interface.toml not a TOML document')
        return pins, unknown
    gpio = interface.get('gpio', {})
    if not isinstance(gpio, dict) or gpio.get('numbering', 'BCM') != 'BCM':
        unknown.append('interface GPIO numbering is not BCM')
    registers = interface.get('shift_registers', {})
    channels = {}
    if not isinstance(registers, dict):
        unknown.append('[shift_registers] is not a table')
    else:
        for name, group in registers.items():
            label = f'shift_registers.{name}'
            if not isinstance(group, dict):
                unknown.append(f'{label} is not a table')
                continue
            for key in ('load_pin', 'clock_pin', 'data_pin'):
                append(group.get(key), f'{label}.{key}')
            extra = set(group) - {'type', 'load_pin', 'clock_pin', 'data_pin', 'chips'}
            if extra:
                unknown.append(f'{label} has unknown settings: ' + ', '.join(sorted(extra)))
            chips = group.get('chips', 1)
            if (group.get('type') != '74hc165' or type(chips) is not int
                    or not 1 <= chips <= 8 or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', name)):
                unknown.append(f'{label} has invalid type, identifier or chip count')
            else:
                channels[name] = chips * 8
    used_channels = set()
    for section, required in (('buttons', REQUIRED_BUTTONS),
                              ('encoder', {'encoder_a', 'encoder_b', 'encoder_sw'})):
        group = interface.get(section)
        if not isinstance(group, dict):
            unknown.append(f'[{section}] missing or invalid in interface.toml')
            continue
        for name in sorted(required - group.keys()):
            unknown.append(f'{section}.{name} not specified')
        accepted = required | ({'speaker_select'} if section == 'buttons' else set())
        for name, pin in group.items():
            if name not in accepted:
                continue
            label = f'{section}.{name}'
            if section == 'buttons':
                if name == 'speaker_select' and pin in (-1, '', 'null'):
                    continue
                if isinstance(pin, str):
                    match = re.fullmatch(r'([A-Za-z][A-Za-z0-9_]*):(0|[1-9][0-9]*)', pin)
                    if (match is None or match[1] not in channels or
                            len(match[2]) > 2 or int(match[2]) >= channels[match[1]]):
                        unknown.append(f'invalid shift register channel for {label}: {pin!r}')
                    elif pin in used_channels:
                        unknown.append(f'duplicate shift register channel for {label}: {pin!r}')
                    else:
                        used_channels.add(pin)
                    continue
            append(pin, label)
    return pins, unknown


def preflight_lines(player: dict, interface: dict | None, target: str,
                    *, backlight_pin: int | None = None,
                    proposed_display: dict | None = None) -> tuple[str, ...]:
    """Conservative configuration-only report; BLOCKED never means hardware tested."""
    if target not in CANDIDATES:
        raise ValueError('unknown display candidate: ' + target)
    if not isinstance(player, dict):
        raise ValueError('player configuration must be a table')
    display = player.get('display', {})
    if not isinstance(display, dict):
        raise ValueError('[display] must be a table')
    candidate = display if proposed_display is None else proposed_display
    if not isinstance(candidate, dict):
        raise ValueError('proposed display must be a table')
    size, state, rotation = CANDIDATES[target]
    dc = candidate.get('dc_pin', 25)
    reset = candidate.get('rst_pin', 24)
    pins, unknown = _mapped_pins(player, interface)
    lines = [f'\nDisplay change preflight (READ-ONLY): {target}',
             f'  Candidate: {size}, {state}',
             f'  Current configured controller: {display.get("controller", "ssd1327")}',
             f'  Proposed DC/RESET: BCM{dc}/BCM{reset} (configuration, not detection)',
             '  Result: READ-ONLY - no hardware change authorized.' if target in ('ssd1327', 'ssd1351') else
             '  Result: BLOCKED - this report does not enable display switching.']
    if target in ('ssd1327', 'ssd1351'):
        lines.append('  SSD1327 and SSD1351 are supported by the live display service.')
    else:
        lines.append('  BLOCKER: no live player/UI, service and shutdown integration for this controller.')
        lines.append(f'  Standalone project test orientation: rotation {rotation} degrees.')
        lines.append('  Required: verify module wiring, actual orientation and rendering on hardware.')
    if target == 'st7735s':
        lines.extend(('  Documented test: RGB, panel offsets X=2/Y=1.',
                      '  Backlight: active-high, requires explicit safe GPIO assignment.'))
        if backlight_pin is None:
            unknown.append('ST7735S backlight pin not selected')
        elif type(backlight_pin) is not int or not 0 <= backlight_pin <= 27:
            lines.append(f'  CONFLICT: invalid backlight BCM pin {backlight_pin!r}.')
        else:
            if backlight_pin in SPI0 and backlight_pin != 9:
                lines.append(f'  CONFLICT: BCM{backlight_pin} reserved for SPI0; not an available BL pin.')
            elif backlight_pin in I2C1:
                lines.append(f'  CONFLICT: BCM{backlight_pin} reserved for I2C1.')
            elif backlight_pin == 9:
                unknown.append('BCM9 needs active boot overlay no_miso and SPI-MISO release verified separately.')
            else:
                lines.append(f'  Candidate BL: BCM{backlight_pin}; physical electrical suitability NOT verified.')
            if backlight_pin in (dc, reset):
                lines.append(f'  CONFLICT: BCM{backlight_pin} overlaps proposed display DC/RESET.')
            for other in pins.get(backlight_pin, []):
                lines.append(f'  CONFLICT: BCM{backlight_pin} overlaps {other}.')
    elif backlight_pin is not None:
        lines.append('  CONFLICT: --backlight-pin is only relevant to ST7735S.')
    if dc == reset:
        lines.append(f'  CONFLICT: proposed display DC/RESET both use BCM{dc}.')
    for name, pin in (('DC', dc), ('RESET', reset)):
        if type(pin) is not int or not 0 <= pin <= 27:
            lines.append(f'  CONFLICT: proposed display {name} pin is invalid.')
            continue
        if pin in SPI0:
            lines.append(f'  CONFLICT: proposed display {name} uses reserved SPI0 BCM{pin}.')
        if pin in I2C1:
            lines.append(f'  CONFLICT: proposed display {name} uses reserved I2C1 BCM{pin}.')
        for other in pins.get(pin, []):
            lines.append(f'  CONFLICT: proposed display {name} BCM{pin} overlaps {other}.')
    for pin, owners in sorted(pins.items()):
        if pin in SPI0 - {9} or pin in I2C1:
            bus = 'SPI0' if pin in SPI0 else 'I2C1'
            lines.append(f'  CONFLICT: BCM{pin} reserved for {bus}; assigned to ' + ', '.join(owners) + '.')
        elif pin == 9:
            unknown.append('BCM9 assigned to ' + ', '.join(owners) + '; verify no_miso and SPI-MISO release')
        if len(owners) > 1:
            lines.append(f'  CONFLICT: BCM{pin} assigned to ' + ', '.join(owners) + '.')
    for message in unknown:
        lines.append('  UNKNOWN: ' + message)
    conflict = any(line.startswith('  CONFLICT:') for line in lines)
    status = 'CONFLICT' if conflict else 'INCOMPLETE' if unknown else 'NO KNOWN CONFLICTS'
    lines.append(f'  Pin audit: {status}' + ('; mapping also incomplete' if conflict and unknown else ''))
    lines.extend(('  NOTE: config overlaps do not prove physical wiring or ownership.',
                  '  NOTE: no GPIO, SPI, boot configuration, systemd or TOML file was changed.',
                  ('  Next: resolve conflicts and unknown assignments; verify wiring with power disconnected.'
                   if target in ('ssd1327', 'ssd1351') else
                   '  Next: finish runtime integration and verify physical wiring before allowing selection.')))
    return tuple(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--interface-config', type=Path)
    parser.add_argument('--target', choices=tuple(CANDIDATES), required=True)
    parser.add_argument('--backlight-pin', type=int)
    args = parser.parse_args(argv)
    try:
        with args.config.open('rb') as stream:
            player = tomllib.load(stream)
        interface_path = args.interface_config or args.config.with_name('interface.toml')
        interface, problem = read_interface(interface_path)
        if problem:
            print(problem)
        for line in preflight_lines(player, interface, args.target,
                                    backlight_pin=args.backlight_pin):
            print(line)
        return 0
    except (OSError, ValueError, TypeError, tomllib.TOMLDecodeError) as exc:
        parser.exit(1, f'Display preflight: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
