"""Offline, durable snapshot of a reviewed shutdown migration plan.

This module deliberately exposes no installer, service activation or recovery.
The snapshot is verified from disk before it is returned to its caller.
"""
import json
import ctypes
import errno
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import uuid
from hashlib import sha256

from tools.plan_shutdown_migration import (
    HOOK_DIR, MAX_BYTES, RENDERER, _inventory,
)

VERSION = 1
MAX_MANIFEST = 128 * 1024
_ID = re.compile(r'^[a-f0-9]{32}$')
_HEX = re.compile(r'^[a-f0-9]{64}$')


def _publish_no_replace(source, destination):
    """Linux renameat2: atomic publication without replacing an existing backup."""
    libc = ctypes.CDLL(None, use_errno=True)
    fn = libc.renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(-100, os.fsencode(source), -100, os.fsencode(destination), 1) != 0:
        number = ctypes.get_errno()
        if number == errno.EEXIST:
            raise FileExistsError(destination)
        raise OSError(number, os.strerror(number), str(destination))


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _safe_dir(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('backup parent must be a private administrator-owned directory')


def _valid_path(name):
    return (type(name) is str and (name == RENDERER or
            (name.startswith(HOOK_DIR + '/sonoscdplayer-') and
             '/' not in name[len(HOOK_DIR) + 1:] and
             name[len(HOOK_DIR) + 1:] != '')))


def _write_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as out:
            out.write(data)
            out.flush()
        os.fsync(fd)
    finally:
        os.close(fd)


def _entry(name, original, replacement, index):
    return dict(path=name, original=None if original is None else dict(
        blob=f'original-{index:03d}.bin', size=len(original.data),
        sha256=original.digest, mode=original.mode, uid=original.uid,
        gid=original.gid), replacement=dict(size=len(replacement),
                                          sha256=sha256(replacement).hexdigest()))


def create_backup(root, parent, changes, *, migration_id=None, reviewed_unchanged=None):
    """Snapshot all inventory entries, including unchanged and absent renderer.

    The caller must have already obtained and reviewed ``changes`` from
    plan_migration. All original bytes are checked against a fresh inventory.
    This does not attest to the trustworthiness of replacement binaries.
    """
    root, parent = Path(root), Path(parent)
    _safe_dir(parent)
    ident = migration_id if migration_id is not None else uuid.uuid4().hex
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        raise ValueError('invalid migration identity')
    destination = parent / ident
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    inventory = _inventory(root)
    reviewed_unchanged = {} if reviewed_unchanged is None else reviewed_unchanged
    by_path = {}
    for change in changes:
        if not _valid_path(change.path) or change.path in by_path:
            raise ValueError('invalid or duplicate change path')
        if change.original != inventory.get(change.path):
            raise ValueError('shutdown inventory differs from migration plan')
        if not isinstance(change.replacement, bytes) or len(change.replacement) > MAX_BYTES:
            raise ValueError('invalid replacement')
        by_path[change.path] = change
    if RENDERER not in inventory and RENDERER not in by_path:
        raise ValueError('missing renderer installation in plan')
    for name in inventory:
        if not _valid_path(name):
            raise ValueError('unsafe inventory path')
        if name not in by_path and reviewed_unchanged.get(name) != inventory[name].digest:
            raise ValueError('unreviewed unchanged shutdown artifact: ' + name)
    entries = []
    for index, name in enumerate(sorted(set(inventory) | set(by_path))):
        original = inventory.get(name)
        replacement = by_path[name].replacement if name in by_path else original.data
        entries.append(_entry(name, original, replacement, index))
    manifest = dict(version=VERSION, migration_id=ident, entries=entries)
    encoded = (json.dumps(manifest, sort_keys=True, separators=(',', ':')) + '\n').encode()
    if len(encoded) > MAX_MANIFEST:
        raise ValueError('oversized manifest')
    temp = Path(tempfile.mkdtemp(prefix='.migration-', dir=parent))
    try:
        os.chmod(temp, 0o700)
        for entry in entries:
            meta = entry['original']
            if meta is not None:
                _write_file(temp / meta['blob'], inventory[entry['path']].data)
        _write_file(temp / 'manifest.json', encoded)
        _sync_dir(temp)
        if _inventory(root) != inventory:
            raise ValueError('shutdown inventory changed while backing up')
        _verify(temp, ident)
        if os.path.lexists(destination):
            raise FileExistsError(destination)
        _publish_no_replace(temp, destination)
        _sync_dir(parent)
    finally:
        if temp.exists():
            shutil.rmtree(temp)
    verify_backup(destination)
    return destination


def _verify(directory, ident):
    _safe_dir(directory)
    manifest_path = directory / 'manifest.json'
    raw = _read_blob(manifest_path, MAX_MANIFEST)
    try:
        manifest = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError('invalid backup manifest') from exc
    if (type(manifest) is not dict or set(manifest) != {'version', 'migration_id', 'entries'}
            or type(manifest['version']) is not int or manifest['version'] != VERSION
            or manifest['migration_id'] != ident or type(manifest['entries']) is not list
            or not 1 <= len(manifest['entries']) <= 3):
        raise ValueError('invalid backup manifest structure')
    names, blobs = set(), set()
    for entry in manifest['entries']:
        if type(entry) is not dict or set(entry) != {'path', 'original', 'replacement'}:
            raise ValueError('invalid backup entry')
        name = entry['path']
        if not _valid_path(name) or name in names:
            raise ValueError('invalid backup artifact path')
        names.add(name)
        replacement = entry['replacement']
        _check_digest_record(replacement, {'size', 'sha256'})
        original = entry['original']
        if original is None:
            if name != RENDERER:
                raise ValueError('unexpected absent hook')
            continue
        _check_digest_record(original, {'blob', 'size', 'sha256', 'mode', 'uid', 'gid'})
        blob = original['blob']
        if (type(blob) is not str or not re.fullmatch(r'original-\d{3}\.bin', blob)
                or blob in blobs):
            raise ValueError('invalid backup blob name')
        blobs.add(blob)
        for field in ('mode', 'uid', 'gid'):
            if type(original[field]) is not int or original[field] < 0:
                raise ValueError('invalid original metadata')
        if original['mode'] > 0o7777:
            raise ValueError('invalid original mode')
        data = _read_blob(directory / blob, MAX_BYTES)
        if len(data) != original['size'] or sha256(data).hexdigest() != original['sha256']:
            raise ValueError('corrupt backup blob')
    if RENDERER not in names:
        raise ValueError('missing renderer inventory')
    if {p.name for p in directory.iterdir()} != blobs | {'manifest.json'}:
        raise ValueError('unexpected backup contents')
    return manifest


def _check_digest_record(record, fields):
    if (type(record) is not dict or set(record) != fields or
            type(record['size']) is not int or not 0 <= record['size'] <= MAX_BYTES or
            type(record['sha256']) is not str or not _HEX.fullmatch(record['sha256'])):
        raise ValueError('invalid digest record')


def _read_blob(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                info.st_size > limit or info.st_uid != os.geteuid() or
                stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError('unsafe backup file')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        after = os.fstat(fd)
        if (len(data) != info.st_size or (info.st_size, info.st_ctime_ns, info.st_mtime_ns) !=
                (after.st_size, after.st_ctime_ns, after.st_mtime_ns)):
            raise ValueError('backup file changed during read')
        return data
    finally:
        os.close(fd)


def verify_backup(directory):
    """Validate the complete durable snapshot; never trust manifest paths."""
    directory = Path(directory)
    if not _ID.fullmatch(directory.name):
        raise ValueError('invalid backup directory name')
    return _verify(directory, directory.name)
