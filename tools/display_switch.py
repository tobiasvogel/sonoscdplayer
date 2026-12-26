#!/usr/bin/env python3
"""Change the display, and keep or restore the previous display configuration.

A display switch (configure.py --apply --display-switch) saves player.toml as
player.toml.display-backup, writes the new [display] values and rebuilds the
boot splash, config.txt and the shutdown screen for the new display. Then:
power off, rewire, power on. Playback and the web client do not depend on the
display, so they keep working if the new display stays dark.

Until the next start, a marker in /run makes the next power-off show
"Display change: wait, unplug, connect the new display" on the old display
instead of the normal shutdown screen (the display service still drives the
old display; the rebuilt shutdown programs draw nothing meanwhile).

  --restore   put the saved configuration back and rebuild the screens
  --keep      the new display works: delete the saved configuration
  --web-request restore|keep
              the same, started by the web client through
              sonoscdplayer-display-backup@.service; restore then powers off,
              so the previous display can be reconnected

There is only one saved configuration: a new switch requires keep or restore
of the previous one first. Only key names are printed, never pin values.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'src'))

from tools import config_swap  # noqa: E402
from sonoscdplayer.ui.system_screens import DISPLAY_SWITCH_MARKER  # noqa: E402

BACKUP_SUFFIX = '.display-backup'


class SwitchError(Exception):
    """A refusal or failure with a message that is safe to print."""


def backup_path(player: Path) -> Path:
    return player.with_name(player.name + BACKUP_SUFFIX)


def display_pins(config_bytes: bytes):
    """Validate a player.toml; only controllers the display service drives pass."""
    from sonoscdplayer.hardware.displays.pins import DisplayPins
    try:
        parsed = tomllib.loads(config_bytes.decode('utf-8'))
        values = parsed.get('display', {})
        if not isinstance(values, dict):
            raise ValueError('[display] must be a table')
        return DisplayPins(**values)
    except (UnicodeError, tomllib.TOMLDecodeError, TypeError, ValueError) as exc:
        raise SwitchError(f'invalid display configuration ({type(exc).__name__})') from exc


def idle_reason():
    return config_swap.busy_reason(lambda: config_swap.player_state(config_swap.DEFAULT_SOCKET))


def find_assembler(root: Path = ROOT):
    """The pinned splash assembler that setup prepared, if any."""
    found = sorted((root / 'build').glob('raspberrypi-utils-*/splashasm/splash_assembler.py'))
    return found[-1] if found else None


def rebuild_screens(player: Path, *, root: Path = ROOT, run=subprocess.run):
    """Rebuild boot splash, config.txt block and installed shutdown programs."""
    env = os.environ | {'DISPLAY_CONFIG': str(player), 'PYTHON': sys.executable}
    assembler = find_assembler(root)
    if assembler is not None:
        env['SPLASH_ASSEMBLER'] = str(assembler)
    result = run(['sh', str(root / 'tools/install_screens.sh')], cwd=root, env=env, check=False)
    if result.returncode != 0:
        raise SwitchError('rebuilding the boot and shutdown screens failed')


def mark_pending(marker=None, *, out=print):
    """Show the switch instruction at the next shutdown (best effort)."""
    marker = Path(marker or DISPLAY_SWITCH_MARKER)
    try:
        marker.write_bytes(b'')
        os.chmod(marker, 0o644)
    except OSError as exc:
        out(f'note: the next shutdown shows the normal screen ({type(exc).__name__})')


def clear_pending(marker=None):
    try:
        Path(marker or DISPLAY_SWITCH_MARKER).unlink(missing_ok=True)
    except OSError:
        pass


def _write(path: Path, file_bytes: bytes, previous_status: os.stat_result):
    config_swap.replace_atomic(path, file_bytes, mode=stat.S_IMODE(previous_status.st_mode),
                               owner=(previous_status.st_uid, previous_status.st_gid))


def switch(player: Path, new_config_bytes: bytes, *, confirm, busy=idle_reason,
           rebuild=rebuild_screens, out=print, marker=None):
    """Save the current configuration, write the new one and rebuild the screens."""
    player = Path(player)
    backup = backup_path(player)
    if os.path.lexists(backup):
        raise SwitchError('a previous display switch is still open; run --display-keep '
                          'or --display-restore first')
    old_config_bytes = player.read_bytes()
    old, new = display_pins(old_config_bytes), display_pins(new_config_bytes)
    if new == old:
        raise SwitchError('the display configuration is unchanged')
    reason = busy()
    if reason:
        raise SwitchError('stop playback before changing the display: ' + reason)
    if confirm() is not True:
        out('Display switch cancelled; nothing changed.')
        return 1
    if player.read_bytes() != old_config_bytes:
        raise SwitchError('player.toml changed during the review; start again')
    file_status = player.stat()
    _write(backup, old_config_bytes, file_status)
    try:
        _write(player, new_config_bytes, file_status)
        rebuild(player)
    except BaseException as exc:
        out(f'failed ({exc}); restoring the previous display configuration')
        try:
            _write(player, old_config_bytes, file_status)
            rebuild(player)
        except (OSError, SwitchError) as again:
            raise SwitchError(f'restore after failure also failed ({again}); '
                              f'the previous configuration is kept in {backup.name}') from exc
        backup.unlink(missing_ok=True)
        if isinstance(exc, (OSError, SwitchError)):
            raise SwitchError(f'{exc}; previous display configuration restored') from exc
        raise
    mark_pending(marker, out=out)
    out('New display configuration saved; boot and shutdown screens rebuilt.')
    if new.interface == 'i2c' and not Path(f'/dev/i2c-{new.i2c_bus}').exists():
        out(f'The new display uses I2C, which is off (/dev/i2c-{new.i2c_bus} is missing). '
            'Turn it on before the shutdown: sudo raspi-config nonint do_i2c 0')
    out('Next: sudo poweroff (or Shut down in the menu); when the old display shows '
        '"Display change", wait for the shutdown, disconnect power, connect the new '
        'display, power on.')
    out('If the new display stays dark: restore the previous configuration in the web client '
        '(Settings, Display) or in /opt/sonoscdplayer with: '
        'sudo .venv/bin/python tools/configure.py --display-restore')
    out('If it works: confirm it in the web client or with: '
        'sudo .venv/bin/python tools/configure.py --display-keep')
    return 0


def restore(player: Path, *, busy=idle_reason, rebuild=rebuild_screens, out=print,
            marker=None):
    """Put the saved configuration back; the backup is deleted only on success."""
    player = Path(player)
    backup = backup_path(player)
    if not backup.is_file() or backup.is_symlink():
        raise SwitchError('no saved display configuration')
    saved_config_bytes = backup.read_bytes()
    display_pins(saved_config_bytes)
    reason = busy()
    if reason:
        raise SwitchError('stop playback before restoring the display: ' + reason)
    _write(player, saved_config_bytes, player.stat())
    rebuild(player)
    backup.unlink()
    clear_pending(marker)
    out('Previous display configuration restored; boot and shutdown screens rebuilt.')
    return 0


def keep(player: Path, *, out=print, marker=None):
    """The new display works: forget the saved configuration."""
    backup = backup_path(Path(player))
    if not backup.is_file() or backup.is_symlink():
        raise SwitchError('no saved display configuration')
    backup.unlink()
    clear_pending(marker)
    out('New display kept; saved configuration deleted.')
    return 0


def main(argv=None, *, run=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--restore', action='store_true')
    action.add_argument('--keep', action='store_true')
    action.add_argument('--web-request', choices=('restore', 'keep'))
    parser.add_argument('--config', type=Path, help='player.toml (default: installed location)')
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        parser.error('requires root')
    if args.config is None:
        from sonoscdplayer.system.config_paths import player_config
        args.config = player_config()
    try:
        if args.keep or args.web_request == 'keep':
            return keep(args.config)
        restore(args.config)
        if args.web_request == 'restore':
            print('Powering off: reconnect the previous display, then power on.', flush=True)
            run(['systemctl', '--no-block', 'poweroff'], check=True)
        else:
            print('Next: sudo poweroff, reconnect the previous display, power on. '
                  'If it is still connected: sudo systemctl restart sonoscdplayer-oled.service')
        return 0
    except (OSError, SwitchError, subprocess.CalledProcessError) as exc:
        print(f'Display switch: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
