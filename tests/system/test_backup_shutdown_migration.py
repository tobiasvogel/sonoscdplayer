"""Offline durable migration backup regression tests."""
import json
from hashlib import sha256

import pytest

from tools.backup_shutdown_migration import create_backup, verify_backup
from tools.plan_shutdown_migration import HOOK_DIR, RENDERER, Change, Artifact

HOOK = HOOK_DIR + '/sonoscdplayer-final-screen'
OLD = b'\x7fELFold'
NEW = b'\x7fELFnew'


def setup(tmp_path, *, with_renderer=True, with_hook=True):
    root = tmp_path / 'system'
    root.mkdir()
    parent = tmp_path / 'backups'
    parent.mkdir(mode=0o700)
    changes = []
    if with_renderer:
        p = root / RENDERER
        p.parent.mkdir(parents=True)
        p.write_bytes(OLD)
        p.chmod(0o755)
        changes.append(Change(RENDERER, Artifact(OLD, 0o755, p.stat().st_uid, p.stat().st_gid), NEW))
    else:
        changes.append(Change(RENDERER, None, NEW))
    if with_hook:
        p = root / HOOK
        p.parent.mkdir(parents=True)
        p.write_bytes(OLD)
        p.chmod(0o755)
        changes.append(Change(HOOK, Artifact(OLD, 0o755, p.stat().st_uid, p.stat().st_gid), b'#!/bin/sh\nexit 0\n'))
    return root, parent, changes


def test_durable_originals_and_no_live_writes(tmp_path):
    root, parent, changes = setup(tmp_path)
    path = create_backup(root, parent, changes)
    manifest = verify_backup(path)
    assert len(manifest['entries']) == 2
    assert (root / RENDERER).read_bytes() == OLD
    assert (root / HOOK).read_bytes() == OLD
    assert all(e['original']['sha256'] == sha256(OLD).hexdigest() for e in manifest['entries'])
    with pytest.raises(FileExistsError):
        create_backup(root, parent, changes, migration_id=path.name)


def test_absent_renderer(tmp_path):
    root, parent, changes = setup(tmp_path, with_renderer=False, with_hook=False)
    entries = verify_backup(create_backup(root, parent, changes))['entries']
    assert len(entries) == 1 and entries[0]['original'] is None
    assert not (root / RENDERER).exists()


def test_changed_original_fails_before_backup(tmp_path):
    root, parent, changes = setup(tmp_path)
    (root / HOOK).write_bytes(b'\x7fELFchanged')
    with pytest.raises(ValueError, match='inventory'):
        create_backup(root, parent, changes)
    assert list(parent.iterdir()) == []


def test_corrupted_backup_blob(tmp_path):
    root, parent, changes = setup(tmp_path)
    directory = create_backup(root, parent, changes)
    blob = directory / verify_backup(directory)['entries'][0]['original']['blob']
    blob.write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='corrupt'):
        verify_backup(directory)


def test_corrupted_manifest_and_traversal(tmp_path):
    root, parent, changes = setup(tmp_path)
    directory = create_backup(root, parent, changes)
    manifest_path = directory / 'manifest.json'
    data = json.loads(manifest_path.read_text())
    data['entries'][0]['path'] = '../../etc/passwd'
    manifest_path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='path'):
        verify_backup(directory)


def test_unexpected_hook_after_planning(tmp_path):
    root, parent, changes = setup(tmp_path)
    extra = root / (HOOK + '-other')
    extra.write_bytes(OLD)
    extra.chmod(0o755)
    with pytest.raises(ValueError, match='multiple'):
        create_backup(root, parent, changes)


def test_symlink_backup_rejected(tmp_path):
    root, parent, changes = setup(tmp_path)
    directory = create_backup(root, parent, changes)
    blob = directory / verify_backup(directory)['entries'][0]['original']['blob']
    data = blob.read_bytes()
    blob.unlink()
    target = tmp_path / 'target'
    target.write_bytes(data)
    blob.symlink_to(target)
    with pytest.raises(OSError):
        verify_backup(directory)


def test_unexpected_manifest_key(tmp_path):
    root, parent, changes = setup(tmp_path)
    directory = create_backup(root, parent, changes)
    path = directory / 'manifest.json'
    data = json.loads(path.read_text())
    data['unsafe'] = True
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='structure'):
        verify_backup(directory)


def test_unchanged_hook_requires_explicit_digest(tmp_path):
    root, parent, changes = setup(tmp_path)
    changes = changes[:1]
    with pytest.raises(ValueError, match='unreviewed unchanged'):
        create_backup(root, parent, changes)
    directory = create_backup(root, parent, changes,
                              reviewed_unchanged={HOOK: sha256(OLD).hexdigest()})
    assert len(verify_backup(directory)['entries']) == 2


def test_failed_backup_sync_does_not_publish(tmp_path, monkeypatch):
    from tools import backup_shutdown_migration as backup
    root, parent, changes = setup(tmp_path)
    def fail_sync(path):
        raise OSError('simulated sync error')
    monkeypatch.setattr(backup, '_sync_dir', fail_sync)
    with pytest.raises(OSError, match='sync error'):
        create_backup(root, parent, changes)
    assert list(parent.iterdir()) == []
    assert (root / RENDERER).read_bytes() == OLD


def test_missing_backup_blob(tmp_path):
    root, parent, changes = setup(tmp_path)
    directory = create_backup(root, parent, changes)
    blob = directory / verify_backup(directory)['entries'][0]['original']['blob']
    blob.unlink()
    with pytest.raises(OSError):
        verify_backup(directory)
