#!/usr/bin/env python3
"""Pin check for the display: conflicts with buses, LEDs, buttons and encoder.

Configuration only: never probes hardware. Used by the hardware review in
setup and by the display switch.
"""
from __future__ import annotations

import re
from pathlib import Path
import tomllib

CANDIDATES = {
    'ssd1351': ('128x128', 'RGB OLED'),
    'ssd1327': ('128x128', 'grayscale OLED'),
    'sh1107': ('128x64', 'monochrome OLED'),
    'st7735s': ('160x128', 'color LCD'),
    'gc9a01': ('240x240', 'round color LCD'),
    'hd44780_16x2': ('16x2', 'character LCD on I2C'),
    'hd44780_20x4': ('20x4', 'character LCD on I2C'),
}
SPI0 = {7, 8, 9, 10, 11}
# Keep I2C1 available for the optional ambient-light sensor.
I2C1 = {2, 3}
REQUIRED_BUTTONS = {'power', 'connect', 'previous', 'stop',
                    'playpause', 'skip', 'volume_up', 'volume_dn'}
# May be missing or -1 (not installed); see OPTIONAL_BUTTONS in event_engine.
OPTIONAL_BUTTONS = {'speaker_select', 'eject'}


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
    try:
        from sonoscdplayer.hardware.fan import fan_config
        fan = fan_config(player)
    except ValueError as exc:
        unknown.append(str(exc))
    else:
        if fan.enabled:
            append(fan.pin, 'fan.pin')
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
        accepted = required | (OPTIONAL_BUTTONS if section == 'buttons' else set())
        for name, pin in group.items():
            if name not in accepted:
                continue
            label = f'{section}.{name}'
            if section == 'buttons':
                if name in OPTIONAL_BUTTONS and pin in (-1, '', 'null'):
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


def preflight_lines(player: dict, interface: dict | None, target_controller: str,
                    *, proposed_display: dict | None = None) -> tuple[str, ...]:
    """Configuration-only report; a clean result never means the wiring was tested."""
    if target_controller not in CANDIDATES:
        raise ValueError('unknown display candidate: ' + target_controller)
    if not isinstance(player, dict):
        raise ValueError('player configuration must be a table')
    display = player.get('display', {})
    if not isinstance(display, dict):
        raise ValueError('[display] must be a table')
    candidate = display if proposed_display is None else proposed_display
    if not isinstance(candidate, dict):
        raise ValueError('proposed display must be a table')
    size, kind = CANDIDATES[target_controller]
    dc_pin = candidate.get('dc_pin', 25)
    reset = candidate.get('rst_pin', 24)
    pins, unknown = _mapped_pins(player, interface)
    lines = [f'\nDisplay pin check: {target_controller} ({size}, {kind})',
             f'  Current configured controller: {display.get("controller", "ssd1327")}']
    if target_controller.startswith('hd44780_'):
        address = candidate.get('i2c_address', 0x27)
        bus = candidate.get('i2c_bus', 1)
        lines.append(f'  Proposed I2C{bus} address: '
                     + (f'0x{address:02X}' if type(address) is int else repr(address))
                     + ' (SDA BCM2, SCL BCM3; shared with the light sensor at 0x52)')
        if type(address) is not int or not 0x03 <= address <= 0x77:
            lines.append('  CONFLICT: proposed I2C address is invalid.')
        elif address == 0x52:
            lines.append('  CONFLICT: proposed I2C address 0x52 is the light sensor (APDS9306).')
        dc_pin = reset = None
    else:
        lines.append(f'  Proposed DC/RESET: BCM{dc_pin}/BCM{reset} (configuration, not detection)')
    if dc_pin is None:
        pass
    elif dc_pin == reset:
        lines.append(f'  CONFLICT: proposed display DC/RESET both use BCM{dc_pin}.')
    for name, pin in (('DC', dc_pin), ('RESET', reset)) if dc_pin is not None else ():
        if type(pin) is not int or not 0 <= pin <= 27:
            lines.append(f'  CONFLICT: proposed display {name} pin is invalid.')
            continue
        if pin in SPI0:
            lines.append(f'  CONFLICT: proposed display {name} uses reserved SPI0 BCM{pin}.')
        if pin in I2C1:
            lines.append(f'  CONFLICT: proposed display {name} uses reserved I2C1 BCM{pin}.')
        for other in pins.get(pin, []):
            lines.append(f'  CONFLICT: proposed display {name} BCM{pin} overlaps {other}.')
    backlight = candidate.get('backlight_pin', -1)
    if backlight not in (-1, None):
        if type(backlight) is not int or not 0 <= backlight <= 27:
            lines.append('  CONFLICT: proposed display backlight pin is invalid.')
        else:
            if backlight in SPI0 - {9}:
                lines.append(f'  CONFLICT: proposed display backlight uses reserved SPI0 BCM{backlight}.')
            if backlight in I2C1:
                lines.append(f'  CONFLICT: proposed display backlight uses reserved I2C1 BCM{backlight}.')
            if backlight in (dc_pin, reset):
                lines.append(f'  CONFLICT: proposed display backlight BCM{backlight} is also DC or RESET.')
            for other in pins.get(backlight, []):
                lines.append(f'  CONFLICT: proposed display backlight BCM{backlight} overlaps {other}.')
            if backlight == 9:
                lines.append('  NOTE: backlight on BCM9 (SPI MISO): setup and update.sh write '
                             'dtoverlay=spi0-1cs,no_miso; it takes effect after a restart.')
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
    lines.append('  NOTE: config overlaps do not prove physical wiring; verify it with power disconnected.')
    return tuple(lines)
