"""Read-only installation snapshot for a prepared display transition.

The coordinator must serialize installation changes, provision a private
administrator-owned directory under a trusted parent, and keep the snapshot
until recovery or confirmation is complete. No installed file is changed.
The experimental exitrd is deliberately unsupported by this workflow.
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import tomllib

from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionState

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
HOOK_DIRECTORY = Path('usr/lib/systemd/system-shutdown')
SHUTDOWN_DISPLAY = Path('usr/local/libexec/sonoscdplayer-shutdown-display')
EXITRD = Path('usr/local/libexec/sonoscdplayer-exitrd/shutdown')
BOOT_FILES = ('config.txt', 'display.bin', 'ssd1327.bin')


def _private_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or
            stat.S_IMODE(info.st_mode) != 0o700):
        raise TransitionError('unsafe snapshot directory')


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_file(path, limit=MAX_FILE_BYTES, *, private=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise TransitionError('invalid snapshot source file')
        if private and (before.st_uid != os.geteuid() or before.st_nlink != 1 or
                        stat.S_IMODE(before.st_mode) != 0o600):
            raise TransitionError('unsafe snapshot file')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        after = os.fstat(fd)
        if (len(data) != before.st_size or len(data) > limit or
                (before.st_mtime_ns, before.st_ctime_ns, before.st_size) !=
                (after.st_mtime_ns, after.st_ctime_ns, after.st_size)):
            raise TransitionError('snapshot source changed during read')
        return data, before
    finally:
        os.close(fd)


def _write_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _exists(path):
    # A dangling symlink is not an absent artifact.
    return os.path.lexists(path)


def _sources(player_config, boot_directory, system_root):
    sources = {'player.toml': (player_config, True),
               **{'boot-' + name: (boot_directory / name, name == 'config.txt')
                  for name in BOOT_FILES},
               'shutdown-display': (system_root / SHUTDOWN_DISPLAY, False)}
    hooks = system_root / HOOK_DIRECTORY
    if _exists(hooks):
        if not hooks.is_dir():
            raise TransitionError('invalid shutdown hook directory')
        for hook in sorted(hooks.glob('sonoscdplayer-*')):
            sources['hook-' + hook.name] = (hook, True)
    return sources


def _record(path, required):
    try:
        data, info = _read_file(path)
    except FileNotFoundError:
        if required or _exists(path):
            raise TransitionError('required snapshot source missing') from None
        return None, None
    return data, {'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data),
                  'mode': stat.S_IMODE(info.st_mode), 'uid': info.st_uid,
                  'gid': info.st_gid}


def _check_player(data, state):
    document = tomllib.loads(data.decode('utf-8'))
    try:
        configured = DisplayPins(**document.get('display', {}))
    except (TypeError, ValueError) as exc:
        raise TransitionError('invalid installed display configuration') from exc
    if configured != state.confirmed:
        raise TransitionError('installed display differs from confirmed settings')
    service = document.get('service', {})
    if not isinstance(service, dict) or service.get('experimental_safe_screen', False) is not False:
        raise TransitionError('experimental exitrd is not supported by display transitions')


def create_snapshot(directory, state, *, player_config, boot_directory, system_root=Path('/')):
    """Publish a complete immutable-by-convention snapshot for this transition.

    Required sources are player.toml and boot config.txt. Optional absent
    artifacts are recorded explicitly. All project shutdown hooks are saved,
    including scripts. The full TOML is evidence, not permission to overwrite
    unrelated settings on rollback. The caller must prevent concurrent config
    or artifact installation for the duration of this operation.
    """
    if not isinstance(state, TransitionState) or state.phase != 'prepared':
        raise TransitionError('snapshot requires a prepared display transition')
    directory = Path(directory)
    _private_directory(directory)
    root = Path(system_root)
    player = Path(player_config)
    boot = Path(boot_directory)
    destination = directory / ('backup-' + state.transition_id)
    if _exists(destination):
        raise TransitionError('display transition snapshot already exists')
    if any(_exists(root / path) for path in (EXITRD, 'run/initramfs/shutdown',
               'etc/systemd/system/sonoscdplayer-exitrd.service')):
        raise TransitionError('experimental exitrd must be disabled before display transition')
    sources = _sources(player, boot, root)
    staging = Path(tempfile.mkdtemp(prefix='.backup-', dir=directory))
    try:
        entries = {}
        for name, (source, required) in sources.items():
            data, record = _record(source, required)
            if name == 'player.toml':
                _check_player(data, state)
            entries[name] = record
            if record is not None:
                _write_file(staging / name, data)
        # Detect ordinary concurrent edits, additions and removals before publication.
        if sources != _sources(player, boot, root):
            raise TransitionError('snapshot source set changed')
        for name, (source, required) in sources.items():
            if _record(source, required)[1] != entries[name]:
                raise TransitionError('snapshot sources changed before publication')
        manifest = {'version': 1, 'transition_id': state.transition_id,
                    'confirmed': asdict(state.confirmed), 'files': entries}
        raw = (json.dumps(manifest, sort_keys=True, indent=2) + '\n').encode('utf-8')
        if len(raw) > MAX_MANIFEST_BYTES:
            raise TransitionError('snapshot manifest too large')
        _write_file(staging / 'manifest.json', raw)
        _sync_directory(staging)
        # A populated existing snapshot cannot be replaced by rename on Linux.
        os.rename(staging, destination)
        _sync_directory(directory)
        return destination
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def verify_snapshot(directory, state):
    """Check manifest identity, file set, hashes and recorded metadata.

    Does not restore anything. A damaged snapshot is an error, not a reason
    to silently use a different backup or the example configuration.
    """
    if not isinstance(state, TransitionState) or state.transition_id is None:
        raise TransitionError('snapshot requires an identified display transition')
    directory = Path(directory)
    _private_directory(directory)
    snapshot = directory / ('backup-' + state.transition_id)
    _private_directory(snapshot)
    raw, _ = _read_file(snapshot / 'manifest.json', MAX_MANIFEST_BYTES, private=True)
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise TransitionError('duplicate snapshot manifest key')
            result[key] = value
        return result
    manifest = json.loads(raw, object_pairs_hook=unique)
    if (type(manifest) is not dict or set(manifest) != {'version', 'transition_id', 'confirmed', 'files'} or
            type(manifest['version']) is not int or manifest['version'] != 1 or
            manifest['transition_id'] != state.transition_id or
            manifest['confirmed'] != asdict(state.confirmed)):
        raise TransitionError('snapshot manifest does not match transition')
    entries = manifest['files']
    fixed = {'player.toml', 'shutdown-display', *('boot-' + name for name in BOOT_FILES)}
    if type(entries) is not dict or not fixed <= set(entries):
        raise TransitionError('incomplete snapshot manifest')
    expected = {'manifest.json'}
    for name, record in entries.items():
        hook = name.startswith('hook-sonoscdplayer-') and Path(name).name == name
        if name not in fixed and not hook:
            raise TransitionError('unknown snapshot artifact')
        if record is None:
            if name in ('player.toml', 'boot-config.txt') or hook:
                raise TransitionError('required snapshot artifact absent')
            continue
        if (type(record) is not dict or set(record) != {'sha256', 'size', 'mode', 'uid', 'gid'} or
                any(type(record[k]) is not int or record[k] < 0 for k in ('size', 'mode', 'uid', 'gid')) or
                record['mode'] > 0o7777):
            raise TransitionError('invalid snapshot artifact metadata')
        data, _ = _read_file(snapshot / name, private=True)
        if len(data) != record['size'] or hashlib.sha256(data).hexdigest() != record['sha256']:
            raise TransitionError('snapshot artifact checksum mismatch')
        if name == 'player.toml':
            _check_player(data, state)
        expected.add(name)
    if {path.name for path in snapshot.iterdir()} != expected:
        raise TransitionError('unexpected snapshot files')
    return manifest
