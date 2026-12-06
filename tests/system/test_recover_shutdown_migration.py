"""Recovery tests confined to temporary simulated system roots."""
import json

import pytest

from tools import install_shutdown_migration as installer
from tools import recover_shutdown_migration as recovery
from tools.backup_shutdown_migration import verify_backup
from tools.plan_shutdown_migration import RENDERER
from test_install_shutdown_migration import fixture, state, HOOK, OLD, NEW


def install(tmp_path, **options):
    root, backup, changes = fixture(tmp_path, **options)
    installer.install_simulated(root, backup, changes, authorize=True)
    return root, backup


def test_preview_and_restore(tmp_path):
    root, backup = install(tmp_path)
    assert set(recovery.recover_simulated(root, backup)) == {HOOK, RENDERER}
    assert state(backup)['status'] == 'installed'
    assert (root / RENDERER).read_bytes() == NEW
    assert recovery.recover_simulated(root, backup, authorize=True) == (HOOK, RENDERER)
    assert (root / RENDERER).read_bytes() == OLD
    assert (root / HOOK).read_bytes() == OLD
    assert state(backup)['status'] == 'restored'
    assert recovery.recover_simulated(root, backup, authorize=True) == ()
    assert verify_backup(backup)


def test_original_permissions(tmp_path):
    root, backup, changes = fixture(tmp_path)
    # Rebuild the snapshot with a different reviewed original mode.
    from dataclasses import replace
    from tools.backup_shutdown_migration import create_backup
    path = root / RENDERER
    path.chmod(0o750)
    changes[0] = replace(changes[0], original=replace(changes[0].original, mode=0o750))
    backup = create_backup(root, backup.parent, changes)
    installer.install_simulated(root, backup, changes, authorize=True)
    recovery.recover_simulated(root, backup, authorize=True)
    assert path.stat().st_mode & 0o777 == 0o750


def test_originally_absent(tmp_path):
    root, backup = install(tmp_path, with_renderer=False, with_hook=False)
    recovery.recover_simulated(root, backup, authorize=True)
    assert not (root / RENDERER).exists()
    assert recovery.recover_simulated(root, backup, authorize=True) == ()


def test_partial_install(tmp_path, monkeypatch):
    root, backup, changes = fixture(tmp_path)
    original = installer._replace
    def fail(path, artifact):
        if path == root / HOOK:
            raise OSError('interrupted')
        original(path, artifact)
    monkeypatch.setattr(installer, '_replace', fail)
    with pytest.raises(OSError):
        installer.install_simulated(root, backup, changes, authorize=True)
    assert recovery.recover_simulated(root, backup, authorize=True) == (RENDERER,)
    assert state(backup)['status'] == 'restored'


def test_interrupted_recovery(tmp_path, monkeypatch):
    root, backup = install(tmp_path)
    original = recovery._replace
    def fail(path, artifact):
        if path == root / RENDERER:
            raise OSError('interrupted')
        original(path, artifact)
    with monkeypatch.context() as m:
        m.setattr(recovery, '_replace', fail)
        with pytest.raises(OSError):
            recovery.recover_simulated(root, backup, authorize=True)
    assert state(backup)['status'] == 'recovering'
    assert (root / HOOK).read_bytes() == OLD
    assert recovery.recover_simulated(root, backup, authorize=True) == (RENDERER,)
    assert verify_backup(backup)


@pytest.mark.parametrize('mutation', ['bytes', 'mode', 'missing', 'extra'])
def test_unknown_state_is_not_overwritten(tmp_path, mutation):
    root, backup = install(tmp_path)
    path = root / HOOK
    if mutation == 'bytes':
        path.write_bytes(b'foreign')
    elif mutation == 'mode':
        path.chmod(0o700)
    elif mutation == 'missing':
        path.unlink()
    else:
        path.with_name(path.name + '-extra').write_bytes(OLD)
    with pytest.raises(ValueError):
        recovery.recover_simulated(root, backup, authorize=True)
    assert (root / RENDERER).read_bytes() == NEW
    assert state(backup)['status'] == 'installed'


def test_corrupt_backup(tmp_path):
    root, backup = install(tmp_path)
    next(backup.glob('original-*.bin')).write_bytes(b'corrupt')
    with pytest.raises(ValueError):
        recovery.recover_simulated(root, backup, authorize=True)
    assert (root / RENDERER).read_bytes() == NEW


@pytest.mark.parametrize('field,value', [('root', '/'), ('status', 'unknown'),
                                         ('manifest_sha256', '0'*64)])
def test_bad_journal(tmp_path, field, value):
    root, backup = install(tmp_path)
    journal = backup.parent / (backup.name + '.state.json')
    payload = state(backup)
    payload[field] = value
    journal.write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        recovery.recover_simulated(root, backup, authorize=True)
    assert (root / RENDERER).read_bytes() == NEW


def test_no_journal(tmp_path):
    root, backup, _ = fixture(tmp_path)
    with pytest.raises(ValueError, match='journal'):
        recovery.recover_simulated(root, backup, authorize=True)


def test_retry_after_final_sync_failure(tmp_path, monkeypatch):
    root, backup = install(tmp_path)
    with monkeypatch.context() as m:
        def fail(path):
            raise OSError('sync failed')
        m.setattr(recovery, '_sync_dir', fail)
        with pytest.raises(OSError):
            recovery.recover_simulated(root, backup, authorize=True)
    assert state(backup)['status'] == 'recovering'
    assert recovery.recover_simulated(root, backup, authorize=True) == ()
    assert state(backup)['status'] == 'restored'


def test_retry_after_restored_journal_sync_failure(tmp_path, monkeypatch):
    root, backup = install(tmp_path)
    sync = installer._sync_dir
    def fail_final(path):
        if path == backup.parent and state(backup)['status'] == 'restored':
            raise OSError('final journal sync failed')
        sync(path)
    with monkeypatch.context() as m:
        m.setattr(installer, '_sync_dir', fail_final)
        with pytest.raises(OSError, match='final journal'):
            recovery.recover_simulated(root, backup, authorize=True)
    assert state(backup)['status'] == 'restored'
    assert recovery.recover_simulated(root, backup, authorize=True) == ()


def test_duplicate_journal_field(tmp_path):
    root, backup = install(tmp_path)
    journal = backup.parent / (backup.name + '.state.json')
    journal.write_text(journal.read_text().replace('"version": 1', '"version": 1, "version": 1'))
    with pytest.raises(ValueError, match='duplicate'):
        recovery.recover_simulated(root, backup, authorize=True)


def test_foreign_originally_absent_renderer(tmp_path):
    root, backup = install(tmp_path, with_renderer=False, with_hook=False)
    (root / RENDERER).write_bytes(b'foreign')
    with pytest.raises(ValueError, match='unknown'):
        recovery.recover_simulated(root, backup, authorize=True)
    assert (root / RENDERER).read_bytes() == b'foreign'
