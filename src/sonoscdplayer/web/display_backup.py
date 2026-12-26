"""Keep or restore the display configuration saved before a display switch.

The web service cannot write the root-owned configuration. It only reads the
saved copy and asks systemd to start one of two fixed root oneshot instances,
which polkit/50-sonoscdplayer-display.rules allows for the service account.
No pin values, paths or systemd output are published.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tomllib

from sonoscdplayer.system import config_paths

SYSTEMCTL = '/usr/bin/systemctl'
UNIT = 'sonoscdplayer-display-backup@{}.service'
ACTIONS = ('restore', 'keep')
BACKUP_SUFFIX = '.display-backup'  # same as tools/display_switch.py
MAX_BYTES = 1024 * 1024
IDLE_MODES = frozenset({'NO_DISC', 'STOPPED', 'ERROR'})


class DisplayBackupUnavailable(Exception):
    """Nothing to keep or restore, or systemd refused the request."""


def backup_path(player: Path | None = None) -> Path:
    """Where a display switch keeps the previous player.toml."""
    player = Path(player or config_paths.player_config())
    return player.with_name(player.name + BACKUP_SUFFIX)


def _controller(path: Path):
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        display = tomllib.loads(path.read_text(encoding='utf-8')).get('display', {})
        value = display.get('controller', 'ssd1327') if isinstance(display, dict) else None
        return value if isinstance(value, str) and value.isalnum() and len(value) <= 16 else None
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return None


def _unit_state(action, run):
    try:
        result = run([SYSTEMCTL, 'show', '--property=ActiveState,Result', UNIT.format(action)],
                     capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    state, outcome = values.get('ActiveState'), values.get('Result')
    if state not in ('active', 'activating', 'inactive', 'failed', 'deactivating'):
        return None
    return {'running': state in ('activating', 'active', 'deactivating'),
            'failed': state == 'failed' or outcome not in (None, 'success')}


def snapshot(player: Path | None = None, *, run=subprocess.run) -> dict:
    """Public state for the settings page."""
    player = Path(player or config_paths.player_config())
    backup = backup_path(player)
    try:
        available = backup.is_file() and not backup.is_symlink()
        saved = (datetime.fromtimestamp(backup.stat().st_mtime, timezone.utc).isoformat(timespec='minutes')
                 if available else None)
    except OSError:
        available, saved = False, None
    return {
        'ok': True,
        'available': available,
        'saved': saved,
        'previous': _controller(backup) if available else None,
        'current': _controller(player),
        'restore': _unit_state('restore', run),
        'keep': _unit_state('keep', run),
    }


def player_idle(status: dict) -> bool:
    """The same idle rule as the configuration swap, from a status reply."""
    state = status.get('state') if isinstance(status, dict) else None
    if not isinstance(state, dict):
        return False
    player = state.get('player') or {}
    sonos = state.get('sonos') or {}
    stream = state.get('stream') or {}
    return (isinstance(player, dict) and player.get('mode') in IDLE_MODES and
            isinstance(sonos, dict) and not sonos.get('owned') and
            not sonos.get('group_cleanup_pending') and
            isinstance(stream, dict) and not stream.get('active'))


def request(action: str, player: Path | None = None, *, run=subprocess.run):
    """Start the fixed root oneshot; it runs on after this call returns."""
    if action not in ACTIONS:
        raise ValueError('invalid display backup action')
    backup = backup_path(player)
    if not backup.is_file() or backup.is_symlink():
        raise DisplayBackupUnavailable('no saved display configuration')
    try:
        result = run([SYSTEMCTL, '--no-ask-password', '--no-block', 'start', UNIT.format(action)],
                     capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DisplayBackupUnavailable('systemctl unavailable') from exc
    if result.returncode != 0:
        raise DisplayBackupUnavailable('request refused')
