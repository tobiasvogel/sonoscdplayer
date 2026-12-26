"""WEB-05b: validated, atomic state overlay for three playback settings.

The administrator-owned player.toml is never modified. The player takes a
snapshot of the overlay at startup; the web service may only stage values.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile

from sonoscdplayer.audio.pcm_ring_buffer import MAX_BUFFER_MIB, MIN_BUFFER_MIB
from sonoscdplayer.system.state_files import default_state_dir

FILE_NAME = 'player-settings.json'
FIELDS = ('sonos.use_queue', 'playback.continue', 'streaming.max_buffer_mib')
VERSION = 1
MAX_BYTES = 4096
LOCK_FILE = '.player-settings.lock'


class SettingsConflict(ValueError):
    """A second client changed the settings since they were read."""


def valid(field, value):
    """True if ``value`` is allowed for this playback setting."""
    if field in FIELDS[:2]:
        return type(value) is bool
    if field == FIELDS[2]:
        return type(value) is int and MIN_BUFFER_MIB <= value <= MAX_BUFFER_MIB
    return False


def _base_value(config, field):
    section, config_key = field.split('.')
    group = config.get(section)
    if not isinstance(group, dict):
        if field in FIELDS[:2] and group is None:
            return True  # The documented runtime default.
        raise ValueError('invalid playback configuration')
    value = group.get(config_key, True if field in FIELDS[:2] else None)
    if not valid(field, value):
        raise ValueError('invalid playback configuration')
    return value


def base_values(config):
    """The playback settings from player.toml, without the web overrides.

    Raises:
        ValueError: the configuration is not a table.
    """
    if type(config) is not dict:
        raise ValueError('invalid playback configuration')
    return {field: _base_value(config, field) for field in FIELDS}


def _decode(file_bytes):
    try:
        stored_settings = json.loads(file_bytes.decode('utf-8'))
    except (ValueError, UnicodeError):
        return None
    if (type(stored_settings) is not dict or set(stored_settings) != {'version', 'values'}
            or type(stored_settings['version']) is not int
            or stored_settings['version'] != VERSION):
        return None
    values = stored_settings['values']
    if type(values) is not dict or any(not valid(field, value) for field, value in values.items()):
        return None
    return values


def _read(state_dir):
    """Read only a bounded, regular file. Invalid or missing state is ignored."""
    path = Path(state_dir) / FILE_NAME
    try:
        file_descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except FileNotFoundError:
        return {}, 'none'
    except OSError:
        return {}, 'invalid'
    try:
        file_status = os.fstat(file_descriptor)
        if not stat.S_ISREG(file_status.st_mode) or file_status.st_size > MAX_BYTES:
            return {}, 'invalid'
        with os.fdopen(file_descriptor, 'rb') as stream:
            file_descriptor = -1
            file_bytes = stream.read(MAX_BYTES + 1)
        if len(file_bytes) > MAX_BYTES:
            return {}, 'invalid'
    except OSError:
        return {}, 'invalid'
    finally:
        if file_descriptor >= 0:
            os.close(file_descriptor)
    values = _decode(file_bytes)
    if values is None:
        return {}, 'invalid'
    revision = sha256(file_bytes).hexdigest()
    return values, revision


def read_overrides(state_dir=None):
    """The valid stored delta and an opaque revision for optimistic locking."""
    return _read(default_state_dir() if state_dir is None else state_dir)


def merged(config, *, state_dir=None):
    """Apply only recognized settings, returning a new dict and stored revision."""
    base = base_values(config)
    overlay, revision = read_overrides(state_dir)
    result = deepcopy(config)
    for field in FIELDS:
        section, config_key = field.split('.')
        result.setdefault(section, {})[config_key] = overlay.get(field, base[field])
    return result, revision


def _atomic_write(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError('invalid settings state path')
    file_descriptor, temporary = tempfile.mkstemp(prefix='.player-settings-', suffix='.tmp',
                                                  dir=path.parent)
    try:
        with os.fdopen(file_descriptor, 'wb') as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)



@contextmanager
def _write_lock(state_dir):
    """Serialize revision checks and writes across web server processes."""
    root = Path(state_dir)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_file_descriptor = os.open(root / LOCK_FILE,
                                   os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        if not stat.S_ISREG(os.fstat(lock_file_descriptor).st_mode):
            raise OSError('invalid playback settings lock')
        fcntl.flock(lock_file_descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock_file_descriptor)


def update(config, state_dir, request):
    """Atomically stage a full three-field selection or reset all overrides.

    An interprocess file lock serializes updates. Revision conflicts are
    rejected; a bad base config is not silently replaced by new state.
    """
    if type(request) is not dict or set(request) != {'action', 'revision', 'values'}:
        raise ValueError('invalid playback settings request')
    action, revision, values = request['action'], request['revision'], request['values']
    if action not in ('save', 'reset') or type(revision) is not str or len(revision) > 64:
        raise ValueError('invalid playback settings action')
    if action == 'reset':
        if values != {}:
            raise ValueError('reset must not provide values')
    elif (type(values) is not dict or set(values) != set(FIELDS)
          or any(not valid(field, value) for field, value in values.items())):
        raise ValueError('invalid playback settings values')
    base = base_values(config)
    with _write_lock(state_dir):
        current, current_revision = read_overrides(state_dir)
        if revision != current_revision:
            raise SettingsConflict('settings changed by another client')
        if current_revision == 'invalid':
            # Never clobber a corrupt state file on an ordinary save.
            if action != 'reset':
                raise ValueError('invalid stored settings; reset required')
        path = Path(state_dir) / FILE_NAME
        if action == 'reset':
            if path.is_symlink():
                raise OSError('invalid settings state path')
            path.unlink(missing_ok=True)
        else:
            delta = {field: values[field] for field in FIELDS if values[field] != base[field]}
            if delta:
                payload = (json.dumps({'version': VERSION, 'values': delta},
                                      ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
                _atomic_write(path, payload)
            else:
                if path.is_symlink():
                    raise OSError('invalid settings state path')
                path.unlink(missing_ok=True)
        return read_overrides(state_dir)[1]
