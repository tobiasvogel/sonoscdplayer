#!/usr/bin/env python3
"""Install reviewed rendered units and polkit rules without implicit activation.

Use render_runtime_units.py first. Existing different files and drop-ins block
installation; nothing is replaced implicitly. No changes unless --apply.
"""
import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

UNITS = (
    'sonoscdplayer-player.service', 'sonoscdplayer-led.service',
    'sonoscdplayer-oled.service', 'sonoscdplayer-buttons.service',
    'sonoscdplayer-early-power-led.service',
)
WEB = 'sonoscdplayer-web.service'
RULES = ('50-sonoscdplayer-power.rules', '50-sonoscdplayer-network.rules',
         '50-sonoscdplayer-recovery.rules')
SHUTDOWN_UNITS = ('sonoscdplayer-oled-shutdown-sentinel.service',
                  'sonoscdplayer-shutdown-screen.service')
SENSOR = 'apds9306d.service'
TARGET = 'sonoscdplayer.target'
# Installed with the web client: keep/restore after a display switch, and
# port 80 forwarded to the web client.
PORT80 = 'sonoscdplayer-port80.service'
WEB_EXTRAS = ('sonoscdplayer-display-backup@.service', PORT80, '50-sonoscdplayer-display.rules')
AVAHI_SERVICE = 'sonoscdplayer.service'
EARLY_HELPER = Path('/opt/sonoscdplayer/tools/early_power_led.py')


def plan(rendered, unit_dir, polkit_dir, sensor_unit=None, target_unit=None,
         early_led=False, shutdown_units_dir=None, *, web=False, web_only=False,
         avahi_service=None, avahi_dir=None):
    """Validate all files before any installation; return (source, target) pairs."""
    if web_only and (web or target_unit is not None or sensor_unit is not None
                     or early_led or shutdown_units_dir is not None):
        raise ValueError('web-only cannot install the target or other components')
    files = []
    names = ((WEB,) if web_only else
             UNITS[:4] + ((UNITS[4],) if early_led else ())
             + ((WEB,) if web else ()) + RULES)
    if web or web_only:
        names += WEB_EXTRAS
    for name in names:
        source = rendered / name
        if source.is_file() and not source.is_symlink():
            files.append((source, (unit_dir if name.endswith('.service') else polkit_dir) / name))
        elif name in UNITS[:4] or (early_led and name == UNITS[4]) or name in (WEB, *WEB_EXTRAS):
            raise ValueError(f'Missing required rendered unit: {source}')
    if shutdown_units_dir is not None:
        for name in SHUTDOWN_UNITS:
            source = shutdown_units_dir / name
            if not source.is_file() or source.is_symlink():
                raise ValueError(f'Missing requested shutdown unit: {source}')
            files.append((source, unit_dir / name))
    if target_unit:
        if not target_unit.is_file() or target_unit.is_symlink():
            raise ValueError(f'Missing runtime target: {target_unit}')
        files.append((target_unit, unit_dir / TARGET))
    if sensor_unit:
        if not sensor_unit.is_file() or sensor_unit.is_symlink():
            raise ValueError(f'Missing sensor service: {sensor_unit}')
        files.append((sensor_unit, unit_dir / SENSOR))
    # Announce the web client by zeroconf where avahi is installed.
    if avahi_service is not None and (web or web_only) and avahi_dir is not None and avahi_dir.is_dir():
        if not avahi_service.is_file() or avahi_service.is_symlink():
            raise ValueError(f'Missing avahi service file: {avahi_service}')
        files.append((avahi_service, avahi_dir / AVAHI_SERVICE))
    for src, target in files:
        content = src.read_bytes()
        if b'@SONOSCDPLAYER_' in content:
            raise ValueError(f'Unrendered placeholder in {src}')
        if target.is_symlink():
            raise ValueError(f'Refusing symlink: {target}')
        if target.exists() and target.read_bytes() != content:
            raise ValueError(f'Existing file differs (manual migration required): {target}')
        if target.suffix == '.service':
            dropins = target.parent / (target.name + '.d')
            if dropins.is_dir() and list(dropins.glob('*.conf')):
                raise ValueError(f'Existing drop-ins require review: {dropins}')
    return files


def install_files(files):
    for source, target in files:
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusively create, no replacement of existing files.
        with source.open('rb') as inp:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                with os.fdopen(fd, 'wb') as output:
                    shutil.copyfileobj(inp, output)
            except BaseException:
                target.unlink(missing_ok=True)
                raise
        os.chmod(target, 0o644)
        print(f'Installed {target}')


def check_root_path(path):
    info = path.lstat()
    if (info.st_uid != 0 or info.st_mode & 0o022 or
            not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
        raise ValueError(f'Root-owned, non-writable installation required: {path}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rendered-dir', type=Path, required=True)
    parser.add_argument('--sensor-unit', type=Path)
    parser.add_argument('--target-unit', type=Path,
                        help='Required for a complete runtime installation')
    parser.add_argument('--web', action='store_true',
                        help='Include the local web service in the runtime installation')
    parser.add_argument('--web-only', action='store_true',
                        help='Install only the web service on an existing system')
    parser.add_argument('--early-led', action='store_true', help='Install rendered early LED unit')
    parser.add_argument('--shutdown-units-dir', type=Path,
                        help='Explicitly install both optional SSD1327 shutdown services')
    parser.add_argument('--unit-dir', type=Path, default=Path('/etc/systemd/system'))
    parser.add_argument('--polkit-dir', type=Path, default=Path('/etc/polkit-1/rules.d'))
    parser.add_argument('--avahi-service', type=Path,
                        help='zeroconf announcement of the web client (with --web or --web-only)')
    parser.add_argument('--avahi-dir', type=Path, default=Path('/etc/avahi/services'))
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--enable', action='store_true', help='Enable units for next boot (no start)')
    parser.add_argument('--start', action='store_true', help='Start units now (explicit opt-in)')
    args = parser.parse_args(argv)
    if (args.enable or args.start) and not args.apply:
        parser.error('--enable and --start require --apply')
    if not args.web_only and args.target_unit is None:
        parser.error('--target-unit is required except with --web-only')
    try:
        files = plan(args.rendered_dir, args.unit_dir, args.polkit_dir,
                     args.sensor_unit, args.target_unit, args.early_led,
                     args.shutdown_units_dir, web=args.web, web_only=args.web_only,
                     avahi_service=args.avahi_service, avahi_dir=args.avahi_dir)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for _, target in files:
        print(f'{"Keep" if target.exists() else "Would install"}: {target}')
    if not args.apply:
        print('Preview only; no changes made.')
        return 0
    if os.geteuid() != 0:
        parser.error('--apply requires root')
    if args.early_led:
        # The early boot process runs as root. Never execute a helper from
        # a user-writable development checkout or installation directory.
        try:
            for path in (EARLY_HELPER, *EARLY_HELPER.parents):
                check_root_path(path)
            if not EARLY_HELPER.is_file():
                raise ValueError(f'Missing early LED helper: {EARLY_HELPER}')
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    install_files(files)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    services = [WEB, PORT80] if args.web_only else [TARGET]
    if args.web:
        services += [WEB, PORT80]
    if args.sensor_unit:
        services.append(SENSOR)
    if args.early_led:
        services.append(UNITS[4])
    if args.shutdown_units_dir:
        services.extend(SHUTDOWN_UNITS)
    if args.enable:
        subprocess.run(['systemctl', 'enable', *services], check=True)
    if args.start:
        subprocess.run(['systemctl', 'start', *services], check=True)
    print('Installation completed. No reboot requested.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
