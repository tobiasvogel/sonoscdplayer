#!/usr/bin/env python3
"""Bring installed services, polkit rules and helpers in line with the program.

Used by scripts/update.sh after the program in /opt/sonoscdplayer was
replaced (release) or pulled (Git checkout). Which components are installed
is read from the installed files themselves: the units and rules present, the
service account and the options in the ExecStart lines. Nothing is chosen
anew and the configuration in /etc/sonoscdplayer is never touched.

Each installed file is rendered again from the program and compared:
unchanged files stay, changed files are replaced, files of a component that
is already installed but did not exist in the old version are added (for
example a new polkit rule). Local drop-ins (*.service.d/*.conf) are reported
and left alone. No changes unless --apply.

--add web|sensor installs a component that setup left out: the web client
(with port 80, display keep/restore and the avahi announcement) or the
APDS9306 light sensor service. Its units are enabled; update.sh builds the
sensor helpers, turns on automatic brightness (--enable-ambient) and starts
everything.

--fan PIN|off PLAYER_TOML switches the case fan in player.toml (after a pin
check); update.sh then writes config.txt with tools/fan_config.py.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from tools import install_runtime_services as installer  # noqa: E402
from tools import render_runtime_units as renderer  # noqa: E402

INSTALL_ROOT = Path('/opt/sonoscdplayer')
SHUTDOWN_HOOK = 'sonoscdplayer-final-screen'
# Components that can be added later: option key, label, units to enable.
COMPONENTS = {
    'web': ('web client', (installer.WEB, installer.PORT80)),
    'sensor': ('light sensor', (installer.SENSOR,)),
}
AMBIENT_KEYS = (('display', 'ambient_auto'), ('led_outputs.ambient', 'enabled'))


def _exec_start(path):
    match = re.search(r'^ExecStart=(.*)$', path.read_text(encoding='utf-8'), re.MULTILINE)
    return match.group(1) if match else ''


def _directive(path, name):
    match = re.search(r'^' + re.escape(name) + r'=(.*)$', path.read_text(encoding='utf-8'),
                      re.MULTILINE)
    return match.group(1).strip() if match else None


def installed_options(unit_dir):
    """What setup installed, read back from the unit files."""
    player = unit_dir / installer.UNITS[0]
    if not player.is_file():
        raise ValueError(f'No installed player service in {unit_dir}; run setup first')
    user = _directive(player, 'User')
    if not user:
        raise ValueError('Installed player service has no User=')
    buttons = _exec_start(unit_dir / installer.UNITS[3]) if (unit_dir / installer.UNITS[3]).is_file() else ''
    oled = _exec_start(unit_dir / installer.UNITS[2]) if (unit_dir / installer.UNITS[2]).is_file() else ''
    return {
        'user': user,
        'power_actions': '--power-actions' in buttons.split(),
        'drive_activity_events': '--drive-activity-events' in buttons.split(),
        'connect_gestures': '--connect-gestures' in buttons.split(),
        'network_setup': '--ui-network-setup' in oled.split(),
        'web': (unit_dir / installer.WEB).is_file(),
        'early_led': (unit_dir / installer.UNITS[4]).is_file(),
        'sensor': (unit_dir / installer.SENSOR).is_file(),
        'shutdown_units': all((unit_dir / name).is_file() for name in installer.SHUTDOWN_UNITS),
    }


def desired_files(program, install_root, options, *, unit_dir, polkit_dir, avahi_dir, hook_dir):
    """(content, target, mode) for every file the installed components need."""
    rendered = renderer.render(program / 'systemd', checkout=install_root / 'src',
                               python_venv=install_root / '.venv/bin/python',
                               user=options['user'],
                               power_actions=options['power_actions'],
                               drive_activity_events=options['drive_activity_events'],
                               connect_gestures=options['connect_gestures'],
                               network_setup=options['network_setup'])
    names = list(installer.UNITS[:4]) + list(installer.RULES)
    if options['early_led']:
        names.append(installer.UNITS[4])
    if options['web']:
        names += [installer.WEB, *installer.WEB_EXTRAS]
    files = []
    for name in names:
        if name not in rendered:
            continue          # an option that is off renders no rule
        destination = (unit_dir if name.endswith('.service') else polkit_dir) / name
        files.append((rendered[name].encode('utf-8'), destination, 0o644))
    files.append(((program / 'systemd' / installer.SYSTEMD_TARGET_UNIT).read_bytes(),
                  unit_dir / installer.SYSTEMD_TARGET_UNIT, 0o644))
    if options['shutdown_units']:
        for name in installer.SHUTDOWN_UNITS:
            files.append(((program / 'systemd' / name).read_bytes(), unit_dir / name, 0o644))
    if options['sensor']:
        source = program / 'src/native/apds9306/service' / installer.SENSOR
        files.append((source.read_bytes(), unit_dir / installer.SENSOR, 0o644))
    if options['web'] and avahi_dir.is_dir():
        source = program / 'systemd/avahi' / installer.AVAHI_SERVICE
        files.append((source.read_bytes(), avahi_dir / installer.AVAHI_SERVICE, 0o644))
    hook = hook_dir / SHUTDOWN_HOOK
    # The script version of the hook is copied by setup; a compiled (ELF) hook
    # is rebuilt by install_screens.sh instead.
    if hook.is_file() and not hook.read_bytes().startswith(b'\x7fELF'):
        source = program / 'systemd/sonoscdplayer-final-shutdown-hook'
        files.append((source.read_bytes(), hook, 0o755))
    for content, destination, _ in files:
        if b'@SONOSCDPLAYER_' in content:
            raise ValueError(f'Unrendered placeholder for {destination}')
    return files


def add_components(options, names):
    """Mark components to add; return (added, already installed)."""
    added, present = [], []
    for name in dict.fromkeys(names):
        if name not in COMPONENTS:
            raise ValueError(f'Unknown component: {name}')
        (present if options[name] else added).append(name)
        options[name] = True
    return added, present


def set_player_values(player, values, *, now=None):
    """Set ``{(section, key): value}`` in player.toml; True if anything changed.

    Only these values change; comments and everything else stay. The
    previous file is kept as player.toml.bak-<time>.
    """
    import time
    import tomllib
    from tools.config_swap import replace_atomic
    from tools.configure import replace_values
    player = Path(player)
    if player.is_symlink() or not player.is_file():
        raise ValueError(f'Not a regular file: {player}')
    toml_text = player.read_text(encoding='utf-8')

    def current(parsed, section, key):
        for part in section.split('.'):
            parsed = parsed.get(part, {}) if isinstance(parsed, dict) else {}
        return parsed.get(key) if isinstance(parsed, dict) else None
    parsed = tomllib.loads(toml_text)
    if all(current(parsed, *name) == value for name, value in values.items()):
        return False
    updated = replace_values(toml_text, dict(values))
    check = tomllib.loads(updated)
    if any(current(check, *name) != value for name, value in values.items()):
        raise ValueError('player.toml could not be changed')
    file_status = player.stat()
    options = dict(mode=file_status.st_mode & 0o7777, owner=(file_status.st_uid, file_status.st_gid))
    stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(now))
    backup = player.with_name(f'{player.name}.bak-{stamp}')
    number = 1
    while backup.exists() or backup.is_symlink():
        number += 1
        backup = player.with_name(f'{player.name}.bak-{stamp}-{number}')
    replace_atomic(backup, toml_text.encode('utf-8'), mode=0o600, owner=options['owner'])
    replace_atomic(player, updated.encode('utf-8'), **options)
    return True


def set_fan(player, pin, *, interface=None, now=None):
    """Turn the case fan on at BCM ``pin`` (None: off) in player.toml.

    The pin is checked against everything else configured before anything
    is written. Returns True if player.toml changed.
    """
    import tomllib
    from tools.configure import replace_values
    from tools.display_preflight import read_interface
    from tools.fan_config import pin_problems
    from sonoscdplayer.hardware.fan import fan_config, missing_temperature_values
    from sonoscdplayer.system.config_paths import interface_config
    player = Path(player)
    toml_text = player.read_text(encoding='utf-8')
    current = tomllib.loads(toml_text).get('fan', {})
    if pin is None:
        if not current.get('enabled'):
            return False
        values = {('fan', 'enabled'): False}
    else:
        values = {('fan', 'enabled'): True, ('fan', 'pin'): pin,
                  **missing_temperature_values(current)}
    proposed = tomllib.loads(replace_values(toml_text, values))
    fan_config(proposed)
    parsed, _ = read_interface(Path(interface) if interface else interface_config())
    problems = pin_problems(proposed, parsed)
    if problems:
        raise ValueError('; '.join(problems))
    return set_player_values(player, values, now=now)


def enable_ambient(player, *, now=None):
    """Turn on automatic display and LED brightness; False if both were on."""
    return set_player_values(player, {key: True for key in AMBIENT_KEYS}, now=now)


def plan(files):
    """Split into new, changed and unchanged; refuse symlinks."""
    result = {'new': [], 'changed': [], 'unchanged': [], 'dropins': []}
    for content, destination, mode in files:
        if destination.is_symlink():
            raise ValueError(f'Refusing symlink: {destination}')
        if not destination.exists():
            result['new'].append((content, destination, mode))
        elif destination.read_bytes() != content:
            result['changed'].append((content, destination, mode))
        else:
            result['unchanged'].append((content, destination, mode))
        dropins = destination.parent / (destination.name + '.d')
        if destination.suffix == '.service' and dropins.is_dir() and list(dropins.glob('*.conf')):
            result['dropins'].append(dropins)
    return result


def write(content, destination, mode):
    destination.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary = tempfile.mkstemp(prefix='.' + destination.name + '.',
                                                  dir=destination.parent)
    try:
        with os.fdopen(file_descriptor, 'wb') as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, destination)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main(argv=None, *, run=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--program', type=Path, default=ROOT,
                        help='software whose templates are used (default: this program)')
    parser.add_argument('--install-root', type=Path, default=INSTALL_ROOT)
    parser.add_argument('--unit-dir', type=Path, default=Path('/etc/systemd/system'))
    parser.add_argument('--polkit-dir', type=Path, default=Path('/etc/polkit-1/rules.d'))
    parser.add_argument('--avahi-dir', type=Path, default=Path('/etc/avahi/services'))
    parser.add_argument('--hook-dir', type=Path, default=Path('/usr/lib/systemd/system-shutdown'))
    parser.add_argument('--add', action='append', default=[], choices=sorted(COMPONENTS),
                        help='install a component that setup left out (repeatable)')
    parser.add_argument('--enable-ambient', type=Path, metavar='PLAYER_TOML',
                        help='only turn on automatic display and LED brightness')
    parser.add_argument('--start-buffer', nargs=2, metavar=('yes|no', 'PLAYER_TOML'),
                        help='only switch the start buffer on or off (setup)')
    parser.add_argument('--fan', nargs=2, metavar=('PIN|off', 'PLAYER_TOML'),
                        help='only turn the case fan on at a BCM pin, or off')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--plan', action='store_true', help=argparse.SUPPRESS)  # update.sh: plan only
    args = parser.parse_args(argv)
    if args.start_buffer:
        choice, path = args.start_buffer
        if choice not in ('yes', 'no'):
            parser.error('--start-buffer takes yes or no')
        try:
            set_player_values(path, {('audio_startup', 'start_buffer'): choice == 'yes'})
        except (OSError, ValueError) as exc:
            parser.exit(1, f'Start buffer: {exc}\n')
        print(f'Start buffer {"on" if choice == "yes" else "off"}')
        return 0
    if args.fan:
        choice, path = args.fan
        if choice != 'off' and not re.fullmatch(r'[0-9]{1,2}', choice):
            parser.error('--fan takes a BCM pin (0..27) or off')
        try:
            changed = set_fan(path, None if choice == 'off' else int(choice))
        except (OSError, ValueError) as exc:
            parser.exit(1, f'Fan: {exc}\n')
        state = 'off' if choice == 'off' else f'on BCM{choice}'
        print(f'Case fan {state}' + ('' if changed else ' (unchanged)'))
        return 0
    if args.enable_ambient:
        try:
            changed = enable_ambient(args.enable_ambient)
        except (OSError, ValueError) as exc:
            parser.exit(1, f'Automatic brightness: {exc}\n')
        print('Automatic display and LED brightness turned on' if changed
              else 'Automatic display and LED brightness already on')
        return 0
    try:
        options = installed_options(args.unit_dir)
        enabled = ', '.join(option_name.replace('_', ' ') for option_name, value in options.items()
                            if value is True) or 'core services only'
        added, present = add_components(options, args.add)
        files = desired_files(args.program, args.install_root, options,
                              unit_dir=args.unit_dir, polkit_dir=args.polkit_dir,
                              avahi_dir=args.avahi_dir, hook_dir=args.hook_dir)
        result = plan(files)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Update of services: {exc}\n')
    print(f'Installed components: {enabled}; service account {options["user"]}')
    for name in present:
        print(f'Already installed: {COMPONENTS[name][0]}')
    for name in added:
        print(f'Adding: {COMPONENTS[name][0]}')
    for label, result_group in (('New', 'new'), ('Changed', 'changed')):
        for _, destination, _ in result[result_group]:
            print(f'{label}: {destination}')
    print(f'Unchanged: {len(result["unchanged"])} file(s)')
    for directory in result['dropins']:
        print(f'Note: local drop-ins in {directory} are kept as they are')
    if not args.apply:
        if not args.plan:
            print('Preview only; no changes made.')
        return 0
    if os.geteuid() != 0:
        parser.error('--apply requires root')
    for content, destination, mode in result['new'] + result['changed']:
        write(content, destination, mode)
    if result['new'] or result['changed']:
        run(['systemctl', 'daemon-reload'], check=True)
    # A unit added to an enabled web client (for example port 80) is enabled too.
    new_units = [destination.name for _, destination, _ in result['new']
                 if destination.parent == args.unit_dir and destination.suffix == '.service'
                 and '@' not in destination.name]
    added_units = [unit for name in added for unit in COMPONENTS[name][1]]
    if added_units:
        run(['systemctl', 'enable', *added_units], check=True)
    new_units = [unit for unit in new_units if unit not in added_units]
    if new_units and options['web'] and run(
            ['systemctl', 'is-enabled', '--quiet', installer.WEB], check=False).returncode == 0:
        run(['systemctl', 'enable', *new_units], check=True)
    print(f'Services updated: {len(result["new"])} new, {len(result["changed"])} changed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
