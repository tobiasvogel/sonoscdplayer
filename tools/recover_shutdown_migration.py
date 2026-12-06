"""Explicit recovery of a simulated shutdown migration; no production caller.

The immutable backup and journal are administrator-controlled, not signed.
Recovery never executes either the old or new native programs. The caller must
exclude non-cooperating writers; the shared lock only serializes this protocol.
"""
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path

from tools.backup_shutdown_migration import (
    MAX_MANIFEST, _read_blob, _safe_dir, _sync_dir, verify_backup,
)
from tools.install_shutdown_migration import (
    _check_inventory, _check_tree, _original, _replace, _state,
)
from tools.plan_shutdown_migration import RENDERER, _inventory


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate journal field')
        result[key] = value
    return result


def _record(artifact):
    return dict(sha256=artifact.digest, size=len(artifact.data),
                mode=artifact.mode, uid=artifact.uid, gid=artifact.gid)


def _load(root, backup, journal):
    manifest = verify_backup(backup)
    digest = sha256(_read_blob(backup / 'manifest.json', MAX_MANIFEST)).hexdigest()
    payload = json.loads(_read_blob(journal, MAX_MANIFEST),
                         object_pairs_hook=_unique_object)
    if (type(payload) is not dict or set(payload) != {
            'version', 'migration_id', 'manifest_sha256', 'root', 'status', 'replacements'}
            or type(payload['version']) is not int or payload['version'] != 1
            or payload['migration_id'] != backup.name
            or payload['manifest_sha256'] != digest
            or payload['root'] != str(root)
            or payload['status'] not in ('installing', 'installed', 'recovering', 'restored')
            or type(payload['replacements']) is not dict):
        raise ValueError('invalid migration journal')
    entries = manifest['entries']
    if len(entries) > 2 or set(payload['replacements']) != {e['path'] for e in entries}:
        raise ValueError('journal inventory differs from backup')
    originals = {}
    for entry in entries:
        name = entry['path']
        original = _original(backup, entry)
        if original is not None:
            originals[name] = original
        expected = dict(entry['replacement'])
        if original is not None and expected == dict(sha256=original.digest, size=len(original.data)):
            expected = _record(original)
        else:
            expected.update(mode=0o755, uid=os.geteuid(),
                            gid=original.gid if original else os.getegid())
        actual = payload['replacements'][name]
        if (type(actual) is not dict or actual != expected or
                any(type(actual[k]) is not int for k in ('size', 'mode', 'uid', 'gid'))):
            raise ValueError('journal replacement differs from backup')
    return payload, originals


def _classify(root, originals, replacements):
    _check_tree(root)
    current = _inventory(root)
    if set(current) - set(replacements):
        raise ValueError('unexpected shutdown artifact; manual recovery required')
    for name, record in replacements.items():
        artifact = current.get(name)
        if artifact == originals.get(name):
            continue
        if artifact is None or _record(artifact) != record:
            raise ValueError('unknown shutdown artifact state; manual recovery required: ' + name)
    return current


def recover_simulated(root, backup, *, authorize=False):
    """Preview or restore original files in a private disposable test root.

    No journal means no authorized recovery. An interrupted recovery can be
    retried using the same backup. Unknown file states are never overwritten.
    A restored journal is retained and only verified on subsequent calls.
    """
    root, backup = Path(root), Path(backup)
    if type(authorize) is not bool:
        raise ValueError('authorization must be boolean')
    if root.resolve() == Path('/') or root.absolute() != root.resolve():
        raise ValueError('not a simulated root')
    if backup.absolute() != backup.resolve():
        raise ValueError('unsafe backup path')
    root, backup = root.resolve(), backup.resolve()
    _safe_dir(root)
    _safe_dir(backup.parent)
    if root == backup.parent or root in backup.parents or backup.parent in root.parents:
        raise ValueError('backup and simulated root must be separate')
    fd = os.open(backup.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = backup.parent / (backup.name + '.state.json')
        if set(backup.parent.glob('*.state.json')) != {journal}:
            raise ValueError('missing or competing migration journal')
        payload, originals = _load(root, backup, journal)
        replacements = payload['replacements']
        current = _classify(root, originals, replacements)
        if payload['status'] == 'restored':
            _check_inventory(root, originals)
            if authorize:
                # The final journal rename may have succeeded before fsync failed.
                _sync_dir(journal.parent)
            return ()
        pending = tuple(name for name in sorted(replacements, key=lambda n: n == RENDERER)
                        if current.get(name) != originals.get(name))
        if not authorize:
            return pending
        payload['status'] = 'recovering'
        _state(journal, payload)
        for name in pending:
            _check_inventory(root, current)
            original = originals.get(name)
            path = root / name
            if original is None:
                path.unlink()
                _sync_dir(path.parent)
                del current[name]
            else:
                _replace(path, original)
                current[name] = original
        _check_inventory(root, originals)
        # A previous attempt may have published a file or removed it before
        # directory fsync failed. Sync all target directories before completion.
        for name in replacements:
            _sync_dir((root / name).parent)
        if _load(root, backup, journal) != (payload, originals):
            raise ValueError('backup or journal changed during recovery')
        _check_inventory(root, originals)
        payload['status'] = 'restored'
        _state(journal, payload)
        return pending
    finally:
        os.close(fd)
