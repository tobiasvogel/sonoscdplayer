#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Review and configure wiring before the first hardware service installation."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from tools.configure import display_values, replace_values
from tools.display_preflight import preflight_lines
from sonoscdplayer.hardware.inputs.event_engine import BUTTON_NAMES, OPTIONAL_BUTTONS, load_config
from sonoscdplayer.hardware.leds.led_service import load_config as load_led_config
from sonoscdplayer.system.config_paths import player_config, interface_config


def validate(player_toml_text, interface_toml_text):
    """Use production parsers, then check the complete shared GPIO allocation."""
    player, interface = tomllib.loads(player_toml_text), tomllib.loads(interface_toml_text)
    display = display_values(player)
    with tempfile.TemporaryDirectory(prefix='sonoscdplayer-hardware-') as temporary_directory:
        path = Path(temporary_directory) / 'interface.toml'
        path.write_text(interface_toml_text, encoding='utf-8')
        load_config(path)
        path = Path(temporary_directory) / 'player.toml'
        path.write_text(player_toml_text, encoding='utf-8')
        load_led_config(str(path))
    report = preflight_lines(player, interface, display['controller'],
                             proposed_display=display)
    if any(line.startswith(('  CONFLICT:', '  UNKNOWN:')) for line in report):
        raise ValueError('\n'.join(report))
    return report


def ask_value(label, current, parse, *, read=input, out=print):
    while True:
        value = read(f'{label} [{current}]: ').strip()
        try:
            return parse(value) if value else current
        except ValueError as exc:
            out(f'Invalid selection: {exc}')


def choice(*values):
    def parse(answer_text):
        if answer_text not in values:
            raise ValueError('choose ' + '/'.join(values))
        return answer_text
    return parse


def integer(low, high):
    def parse(answer_text):
        try:
            value = int(answer_text)
        except ValueError:
            raise ValueError(f'enter an integer {low}..{high}') from None
        if not low <= value <= high:
            raise ValueError(f'enter an integer {low}..{high}')
        return value
    return parse


def button_source(answer_text):
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*:(0|[1-9][0-9]*)', answer_text):
        return answer_text
    return integer(0, 27)(answer_text)


def configure(player_toml_text, interface_toml_text, *, sensor, read=input, out=print):
    """Stage both documents together; intermediate pin conflicts are harmless."""
    player, interface = tomllib.loads(player_toml_text), tomllib.loads(interface_toml_text)
    display = display_values(player)
    player_changes, interface_changes = {}, {}

    def ask(staged_changes, section, key, current, parser, label=None):
        value = ask_value(label or f'{section}.{key}', current, parser, read=read, out=out)
        staged_changes[section, key] = value
        return value

    out('All pin numbers are BCM. Check actual wiring with power disconnected.')
    from sonoscdplayer.hardware.displays.runtime import BACKENDS
    controller = ask(player_changes, 'display', 'controller', display['controller'],
                     choice(*BACKENDS))
    backend = BACKENDS[controller]
    out('SPI0/CE0 is fixed by the runtime.')
    for key in ('dc_pin', 'rst_pin'):
        ask(player_changes, 'display', key, display[key], integer(0, 27))
    if backend.needs_backlight_pin:
        out('Backlight (BL): BCM9 works with the spi0-1cs,no_miso overlay, which setup writes.')
        ask(player_changes, 'display', 'backlight_pin',
            display['backlight_pin'] if display['backlight_pin'] != -1 else 9, integer(0, 27))
        out('Backlight control: auto (hardware PWM on BCM12/13/18/19, otherwise software PWM), '
            'switch (on/off only), software_pwm, hardware_pwm.')
        ask(player_changes, 'display', 'backlight_control', display.get('backlight_control', 'auto'),
            choice('auto', 'switch', 'software_pwm', 'hardware_pwm'))
    elif display['backlight_pin'] != -1:
        player_changes['display', 'backlight_pin'] = -1
    rotations = backend.allowed_rotations
    if len(rotations) > 1:
        current_rotation = display['rotation'] if display['rotation'] in rotations else rotations[-1]
        ask(player_changes, 'display', 'rotation', current_rotation,
            lambda answer_text: int(choice(*map(str, rotations))(answer_text)))
    else:
        player_changes['display', 'rotation'] = rotations[0]
    if backend.color:
        ask(player_changes, 'display', 'color_order', display['color_order'], choice('rgb', 'bgr'))
    else:
        player_changes['display', 'color_order'] = 'rgb'
    ask(player_changes, 'display', 'spi_hz', display['spi_hz'], integer(100000, 8000000))
    leds = player.get('led_outputs', {})
    power = ask(player_changes, 'led_outputs', 'power_pin', leds.get('power_pin', 12),
                integer(12, 13))
    player_changes['led_outputs', 'connection_pin'] = 25 - power
    out(f'Connection LED: BCM{25 - power} (the other supported PWM pin).')
    fan = player.get('fan', {})
    current = fan.get('pin', -1) if fan.get('enabled') else -1
    out('Case fan: the BCM pin that switches the fan transistor; -1 = no fan.')
    pin = ask_value('fan.pin', current,
                    lambda answer_text: -1 if answer_text == '-1' else integer(0, 27)(answer_text),
                    read=read, out=out)
    if pin == -1:
        if fan.get('enabled'):
            player_changes['fan', 'enabled'] = False
    else:
        from sonoscdplayer.hardware.fan import missing_temperature_values
        player_changes['fan', 'enabled'] = True
        player_changes['fan', 'pin'] = pin
        for key, value in missing_temperature_values(fan).items():
            player_changes[key] = value
    if not sensor:
        out('No sensor selected: automatic display and LED brightness disabled.')
        player_changes['display', 'ambient_auto'] = False
        player_changes['led_outputs.ambient', 'enabled'] = False
    else:
        for section, key, default in (('display', 'ambient_auto', False),
                                      ('led_outputs.ambient', 'enabled', False)):
            values = display if section == 'display' else leds.get('ambient', {})
            current = 'yes' if values.get(key, default) else 'no'
            value = ask_value(f'{section}.{key} (yes/no)', current, choice('yes', 'no'), read=read, out=out)
            player_changes[section, key] = value == 'yes'
    registers = interface.get('shift_registers', {})
    names = read('Additional 74HC165 register names (space-separated, blank=none): ').split()
    if len(names) != len(set(names)) or any(not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', register_name) for register_name in names):
        raise ValueError('invalid or duplicate shift register name')
    for name in dict.fromkeys([*registers, *names]):
        group = registers.get(name, {})
        section = 'shift_registers.' + name
        interface_changes[section, 'type'] = '74hc165'
        for key in ('load_pin', 'clock_pin', 'data_pin'):
            value = ask(interface_changes, section, key, group.get(key, 'required'), integer(0, 27))
            if type(value) is not int:
                raise ValueError(f'{section}.{key} is required')
        ask(interface_changes, section, 'chips', group.get('chips', 1), integer(1, 8))
    out('Buttons accept a BCM integer or register:channel; speaker_select and eject may be -1 '
        '(not installed). With the drive\'s own eject button within reach, eject = -1 and '
        'speaker_select on the former EJECT pin turn that button into the speaker button.')
    for name in BUTTON_NAMES:
        parse = ((lambda answer_text: -1 if answer_text == '-1' else button_source(answer_text))
                 if name in OPTIONAL_BUTTONS else button_source)
        ask(interface_changes, 'buttons', name, interface['buttons'].get(name, -1), parse)
    for key in ('encoder_a', 'encoder_b', 'encoder_sw'):
        ask(interface_changes, 'encoder', key, interface['encoder'][key], integer(0, 27))
    for section, default_level in (('input_defaults', 'high'), ('encoder_input', 'low')):
        group = interface.get(section, {})
        ask(interface_changes, section, 'pull', group.get('pull', 'off'), choice('off', 'up', 'down'))
        ask(interface_changes, section, 'active_level', group.get('active_level', default_level), choice('high', 'low'))
    overrides = interface.get('button_overrides', {})
    names = read('Buttons needing individual electrical settings (space-separated names, blank=keep): ').split()
    if len(names) != len(set(names)) or any(name not in BUTTON_NAMES for name in names):
        raise ValueError('invalid or duplicate button name')
    for name in names:
        if name in OPTIONAL_BUTTONS and interface_changes['buttons', name] in (-1, '', 'null'):
            raise ValueError(f'Cannot configure an unassigned {name}')
        section = 'button_overrides.' + name
        group = overrides.get(name, {})
        ask(interface_changes, section, 'pull',
            group.get('pull', interface_changes['input_defaults', 'pull']),
            choice('off', 'up', 'down'))
        ask(interface_changes, section, 'active_level', group.get('active_level', interface_changes['input_defaults', 'active_level']),
            choice('high', 'low'))
        ask(interface_changes, section, 'debounce_ms', group.get('debounce_ms', interface.get('input_defaults', {}).get('debounce_ms', 0)),
            integer(0, 250))
    return (replace_values(player_toml_text, player_changes),
            replace_values(interface_toml_text, interface_changes))


def use_color(stream=sys.stdout):
    """Follow setup.sh (SONOSCDPLAYER_COLOR); standalone, colour a terminal only."""
    setting = os.environ.get('SONOSCDPLAYER_COLOR')
    if setting in ('0', '1'):
        return setting == '1'
    return (stream.isatty() and 'NO_COLOR' not in os.environ
            and os.environ.get('TERM', 'dumb') != 'dumb')


def paint(text, style):
    codes = {'heading': '1;36', 'bold': '1', 'ok': '1;32', 'warn': '1;33', 'dim': '2'}
    return f'\033[{codes[style]}m{text}\033[0m' if use_color() else text


def _pin(value):
    if value in (-1, None, '', 'null'):
        return paint('not connected', 'dim')
    if type(value) is str and ':' in value:
        register, channel = value.split(':', 1)
        return f'{register} input {channel}'
    return f'BCM{value}'


def on_or_off(value):
    return 'on' if value else 'off'


def show_wiring(player_toml_text, interface_toml_text, *, out=print):
    """Readable overview, grouped like the device: display, LEDs, buttons, encoder."""
    player, interface = tomllib.loads(player_toml_text), tomllib.loads(interface_toml_text)
    display = display_values(player)
    leds = player.get('led_outputs', {})

    def heading(text):
        out('')
        out(paint(text, 'heading'))

    def row(label, value):
        out(f'  {label:<24} {value}')

    heading('Display')
    row('Controller', f"{display['controller'].upper()} on SPI{display['spi_bus']}, "
                      f"CE{display['spi_device']}, {display['spi_hz'] / 1e6:g} MHz")
    row('DC / RESET', f"{_pin(display['dc_pin'])} / {_pin(display['rst_pin'])}")
    if display['controller'] != 'ssd1327':
        row('Rotation / colours', f"{display['rotation']}° / {display['color_order'].upper()}")
    if display.get('backlight_pin', -1) != -1:
        row('Backlight', f"{_pin(display['backlight_pin'])}, "
                         f"{display.get('backlight_control', 'auto')}")
    row('Automatic brightness', on_or_off(display['ambient_auto']))
    heading('LEDs')
    row('Power LED', _pin(leds.get('power_pin', 12)))
    row('Connection LED', _pin(leds.get('connection_pin', 13)))
    row('Automatic brightness', on_or_off(leds.get('ambient', {}).get('enabled', False)))
    fan = player.get('fan', {})
    if fan.get('enabled'):
        heading('Case fan')
        row('Fan', f"{_pin(fan.get('pin'))}, on at {fan.get('on_celsius', 55)} °C, "
                   f"off below {fan.get('off_celsius', 45)} °C")
    heading('Buttons')
    for name in BUTTON_NAMES:
        row(name, _pin(interface.get('buttons', {}).get(name, -1)))
    encoder = interface.get('encoder', {})
    heading('Rotary encoder')
    row('A / B / push', ' / '.join(_pin(encoder.get(key)) for key in
                                   ('encoder_a', 'encoder_b', 'encoder_sw')))
    registers = interface.get('shift_registers', {})
    if registers:
        heading('Shift registers (74HC165)')
        for name, group in registers.items():
            row(name, f"load {_pin(group.get('load_pin'))}, clock {_pin(group.get('clock_pin'))}, "
                      f"data {_pin(group.get('data_pin'))}, {group.get('chips', 1)} chip(s)")
    heading('Electrical settings')
    defaults = interface.get('input_defaults', {})
    row('Buttons', f"pull {defaults.get('pull', 'off')}, active {defaults.get('active_level', 'high')}, "
                   f"debounce {defaults.get('debounce_ms', 0)} ms")
    push = interface.get('encoder_input', {})
    row('Encoder', f"pull {push.get('pull', 'off')}, push active {push.get('active_level', 'low')}")
    for name, group in interface.get('button_overrides', {}).items():
        row(f'{name} (own)', f"pull {group.get('pull', '-')}, active {group.get('active_level', '-')}, "
                             f"debounce {group.get('debounce_ms', '-')} ms")
    out('')


def show_check(report, *, out=print):
    """Only the result of the pin check; details only when something is wrong."""
    status = next((line.split(':', 1)[1].strip() for line in report
                   if line.startswith('  Pin audit:')), 'unknown')
    out(paint('Pin check: ' + status.lower(), 'ok' if status == 'NO KNOWN CONFLICTS' else 'warn'))


def ask_choice(question, choices, *, read=None):
    """Repeat until one of the offered letters is given; no implicit answer."""
    while True:
        answer = (read or input)(paint(question, 'bold') + ' ').strip().lower()
        if answer in choices:
            return answer
        print('Please answer ' + ', '.join(choices) + '.')


def assert_initial_installation(system_root=Path('/')):
    """Initial wiring editing is only for a system without installed services."""
    units = [system_root / directory for directory in ('etc/systemd/system', 'usr/lib/systemd/system',
                                                        'lib/systemd/system', 'run/systemd/system')]
    if (any(any(directory.glob('sonoscdplayer*.service')) or
            any(directory.glob('sonoscdplayer*.target')) or
            any(directory.glob('sonoscdplayer*.service.d')) for directory in units) or
            os.path.lexists(system_root / 'usr/local/libexec/sonoscdplayer-shutdown-display') or
            any((system_root / 'usr/lib/systemd/system-shutdown').glob('sonoscdplayer-*'))):
        raise ValueError('Existing hardware installation: use ordinary configuration/display switch tools; initial editing is not allowed')


def write_pair(paths, originals, proposals):
    """Preserve owners and modes; undo the first write if the second fails."""
    from tools.config_swap import replace_atomic
    metadata = []
    if paths[0].parent != paths[1].parent:
        raise ValueError('Both hardware files must share the configuration directory')
    directory = paths[0].parent
    file_status = directory.lstat()
    if (not stat.S_ISDIR(file_status.st_mode) or file_status.st_uid != 0
            or file_status.st_mode & 0o022):
        raise ValueError(f'Configuration directory must be root-owned and non-writable: {directory}')
    for path, original in zip(paths, originals, strict=True):
        file_status = path.lstat()
        if (not stat.S_ISREG(file_status.st_mode) or file_status.st_uid != 0
                or file_status.st_mode & 0o022):
            raise ValueError(f'Configuration must be a root-owned regular file: {path}')
        if path.read_bytes() != original:
            raise ValueError(f'Configuration changed during review: {path}')
        metadata.append(dict(mode=stat.S_IMODE(file_status.st_mode),
                             owner=(file_status.st_uid, file_status.st_gid)))
    changed = []
    try:
        for index, (path, original, proposal, options) in enumerate(
                zip(paths, originals, proposals, metadata, strict=True)):
            if proposal != original:
                changed.append(index)
                replace_atomic(path, proposal, **options)
    except BaseException as exc:
        failures = []
        for index in reversed(changed):
            try:
                replace_atomic(paths[index], originals[index], **metadata[index])
            except OSError as rollback:
                failures.append(f'{paths[index].name}: {rollback}')
        if failures:
            raise OSError('Hardware configuration rollback failed: ' + '; '.join(failures)) from exc
        raise


def check_config_files(paths, *, apply=False):
    if paths[0].parent != paths[1].parent:
        raise ValueError('Both hardware files must share the configuration directory')
    if any(not stat.S_ISREG(path.lstat().st_mode) for path in paths):
        raise ValueError('Hardware configuration must contain two regular files')
    if apply:
        for path in (*paths, *paths[0].parents):
            file_status = path.lstat()
            if (file_status.st_uid != 0 or file_status.st_mode & 0o022 or
                    not (stat.S_ISREG(file_status.st_mode) or stat.S_ISDIR(file_status.st_mode))):
                raise ValueError(f'Root-owned non-writable configuration required: {path}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sensor', choices=('yes', 'no'), required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--confirm-existing', action='store_true',
                        help='Validate and explicitly accept existing wiring without editing')
    args = parser.parse_args(argv)
    if args.confirm_existing and not args.apply:
        parser.error('--confirm-existing requires --apply')
    if args.apply and os.geteuid() != 0:
        parser.error('--apply requires root')
    if args.apply and not args.confirm_existing and not sys.stdin.isatty():
        parser.error('Interactive hardware review or --confirm-existing required')
    try:
        paths = (player_config(), interface_config())
        check_config_files(paths, apply=args.apply)
        originals = tuple(path.read_bytes() for path in paths)
        current = tuple(file_bytes.decode('utf-8') for file_bytes in originals)
        proposals = current
        if args.apply and not args.confirm_existing:
            show_wiring(*current)
            try:
                show_check(validate(*current))
            except ValueError as exc:
                print(paint('The configured wiring is not usable yet:', 'warn'))
                print(exc)
            answer = ask_choice('Is this wiring correct? [y]es, [e]dit, [c]ancel:', ('y', 'e', 'c'))
            if answer == 'c':
                raise ValueError('Hardware configuration cancelled')
            if answer == 'e':
                assert_initial_installation()
                proposals = configure(*current, sensor=args.sensor == 'yes', read=input)
        report = validate(*proposals)
        if args.sensor == 'no':
            player = tomllib.loads(proposals[0])
            sensor_already_installed = os.path.lexists('/etc/systemd/system/apds9306d.service')
            if not sensor_already_installed and (display_values(player)['ambient_auto'] or
                    player.get('led_outputs', {}).get('ambient', {}).get('enabled', False)):
                raise ValueError('No sensor selected: disable both ambient brightness options in the hardware configuration')
        if not args.apply or args.confirm_existing or proposals != current:
            show_wiring(*proposals)
            show_check(report)
        if not args.apply:
            print('Preview only; no configuration changed.')
            return 0
        if proposals != current and ask_choice('Use this wiring? [y/n]:', ('y', 'n')) != 'y':
            raise ValueError('Hardware configuration not confirmed')
        encoded = tuple(toml_text.encode('utf-8') for toml_text in proposals)
        if encoded != originals:
            assert_initial_installation()
            write_pair(paths, originals, encoded)
        elif any(path.read_bytes() != original
                 for path, original in zip(paths, originals, strict=True)):
            raise ValueError('Configuration changed during review')
        print('Hardware configuration confirmed; no GPIO or services opened.')
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, EOFError) as exc:
        print(f'Hardware configuration: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
