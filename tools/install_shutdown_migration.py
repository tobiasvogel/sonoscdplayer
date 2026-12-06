"""Offline installation transaction for a simulated system root only.

No CLI or production caller. Native binary provenance, configuration binding,
service quiescence and coordination with other privileged writers are required
before a live installer can use this transaction protocol.
"""
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile

from tools.backup_shutdown_migration import (
    _publish_no_replace, _read_blob, _safe_dir, _sync_dir, _write_file,
    MAX_MANIFEST, verify_backup,
)
from tools.plan_shutdown_migration import Artifact, RENDERER, HOOK_DIR, EXITRD_PATHS, _inventory, _read


def _checked_tree(root, relative):
    """Reject unsafe existing ancestors, including symlinks within the root."""
    path = root
    for part in Path(relative).parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o022):
            raise ValueError('unsafe system directory: ' + str(path))


def _check_tree(root):
    _checked_tree(root, str(Path(RENDERER).parent))
    _checked_tree(root, HOOK_DIR)
    for name in EXITRD_PATHS:
        _checked_tree(root, str(Path(name).parent))


def _original(directory, entry):
    meta = entry['original']
    if meta is None:
        return None
    data = _read_blob(directory / meta['blob'], meta['size'])
    if len(data) != meta['size'] or sha256(data).hexdigest() != meta['sha256']:
        raise ValueError('original backup changed')
    if meta['uid'] != os.geteuid() or meta['mode'] & 0o7022 or not meta['mode'] & 0o100:
        raise ValueError('unsafe original metadata')
    return Artifact(data, meta['mode'], meta['uid'], meta['gid'])


def _expected(directory, manifest, changes):
    originals, replacements = {}, {}
    by_path = {}
    for change in changes:
        if change.path in by_path:
            raise ValueError('duplicate change')
        by_path[change.path] = change
    for entry in manifest['entries']:
        name = entry['path']
        original = _original(directory, entry)
        change = by_path.pop(name, None)
        if change is not None and change.original != original:
            raise ValueError('plan original differs from backup')
        data = change.replacement if change is not None else (original.data if original else None)
        record = entry['replacement']
        if (type(data) is not bytes or len(data) != record['size']
                or sha256(data).hexdigest() != record['sha256']):
            raise ValueError('replacement differs from backup')
        if name == RENDERER:
            if not data.startswith(b'\x7fELF'):
                raise ValueError('invalid renderer')
        elif not data.startswith(b'#!/bin/sh\n'):
            raise ValueError('invalid guarded hook')
        if original is not None:
            originals[name] = original
        replacements[name] = (original if original is not None and original.data == data
                              else Artifact(data, 0o755, os.geteuid(),
                                            original.gid if original else os.getegid()))
    if by_path or len(replacements) > 2:
        raise ValueError('plan inventory differs from backup')
    return originals, replacements


def _check_inventory(root, expected):
    _check_tree(root)
    if _inventory(root) != expected:
        raise ValueError('shutdown inventory changed')


def _replace(path, artifact):
    fd, name = tempfile.mkstemp(prefix='.shutdown-migration-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(artifact.data)
            out.flush()
            os.fchown(out.fileno(), artifact.uid, artifact.gid)
            os.fchmod(out.fileno(), artifact.mode)
            os.fsync(out.fileno())
        os.replace(name, path)
        _sync_dir(path.parent)
        if _read(path) != artifact:
            raise ValueError('installed artifact verification failed')
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def _state(path, payload, *, initial=False):
    encoded = (json.dumps(payload, sort_keys=True) + '\n').encode()
    fd, name = tempfile.mkstemp(prefix='.migration-state-', dir=path.parent)
    os.close(fd)
    os.unlink(name)
    temp = Path(name)
    try:
        _write_file(temp, encoded)
        if initial:
            _publish_no_replace(temp, path)
        else:
            os.replace(temp, path)
        _sync_dir(path.parent)
    finally:
        if temp.exists():
            temp.unlink()


def install_simulated(root, backup, changes, *, authorize=False):
    """Preview or install in a private, disposable test root.

    The root must be a private directory and already contain target parent
    directories. No target directories are created. A durable sibling journal
    records intent before writes and completion after full verification. An
    interrupted journal blocks retries; recovery is a separate operation.
    Authorization here is NOT authorization for a real system deployment.
    """
    root, backup = Path(root), Path(backup)
    if type(authorize) is not bool:
        raise ValueError('authorization must be boolean')
    if root.resolve() == Path('/') or root.absolute() != root.resolve():
        raise ValueError('not a simulated root')
    _safe_dir(root)
    if backup.absolute() != backup.resolve():
        raise ValueError('unsafe backup path')
    _safe_dir(backup.parent)
    if root == backup.parent or root in backup.parents or backup.parent in root.parents:
        raise ValueError('backup and simulated root must be separate')
    # Lock the existing directory inode without creating a lock file in preview.
    fd = os.open(backup.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = backup.parent / (backup.name + '.state.json')
        if any(backup.parent.glob('*.state.json')):
            raise ValueError('migration journal already exists; recovery required')
        manifest = verify_backup(backup)
        digest = sha256(_read_blob(backup / 'manifest.json', MAX_MANIFEST)).hexdigest()
        originals, replacements = _expected(backup, manifest, tuple(changes))
        _check_inventory(root, originals)
        for name in replacements:
            if not (root / name).parent.is_dir():
                raise ValueError('target parent missing')
        if authorize is not True:
            return tuple(name for name in replacements if originals.get(name) != replacements[name])
        # Record full expected metadata, including unchanged artifacts. Keep
        # the backup immutable; a sibling journal survives partial installation.
        payload = dict(version=1, migration_id=backup.name, manifest_sha256=digest,
                       root=str(root.resolve()), status='installing', replacements={
                           name: dict(sha256=a.digest, size=len(a.data), mode=a.mode,
                                      uid=a.uid, gid=a.gid) for name, a in replacements.items()})
        _state(journal, payload, initial=True)
        current = dict(originals)
        for name in sorted(replacements, key=lambda name: name != RENDERER):
            _check_inventory(root, current)
            artifact = replacements[name]
            if current.get(name) != artifact:
                _replace(root / name, artifact)
                current[name] = artifact
        _check_inventory(root, replacements)
        if verify_backup(backup) != manifest or sha256(_read_blob(
                backup / 'manifest.json', MAX_MANIFEST)).hexdigest() != digest:
            raise ValueError('backup changed during installation')
        payload['status'] = 'installed'
        _state(journal, payload)
        return tuple(name for name in replacements if originals.get(name) != replacements[name])
    finally:
        os.close(fd)
