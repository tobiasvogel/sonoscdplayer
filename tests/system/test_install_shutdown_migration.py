"""Simulated installation only; never touch the host shutdown programs."""
import json
import os

import pytest

from tools import install_shutdown_migration as installer
from tools.backup_shutdown_migration import create_backup, verify_backup
from tools.plan_shutdown_migration import RENDERER
from test_backup_shutdown_migration import setup, HOOK, OLD, NEW


def fixture(tmp_path, **options):
    root, parent, changes = setup(tmp_path, **options)
    root.chmod(0o700)
    (root / RENDERER).parent.mkdir(parents=True, exist_ok=True)
    backup = create_backup(root, parent, changes)
    return root, backup, changes


def state(backup):
    return json.loads((backup.parent / (backup.name + '.state.json')).read_text())


def test_preview_and_install(tmp_path):
    root, backup, changes = fixture(tmp_path)
    assert set(installer.install_simulated(root, backup, changes)) == {RENDERER, HOOK}
    assert (root / RENDERER).read_bytes() == OLD
    assert list(backup.parent.iterdir()) == [backup]
    installer.install_simulated(root, backup, changes, authorize=True)
    assert (root / RENDERER).read_bytes() == NEW
    assert (root / HOOK).read_bytes() == changes[1].replacement
    assert state(backup)['status'] == 'installed'
    assert verify_backup(backup)
    with pytest.raises(ValueError, match='recovery'):
        installer.install_simulated(root, backup, changes, authorize=True)


def test_changed_original(tmp_path):
    root, backup, changes = fixture(tmp_path)
    (root / HOOK).write_bytes(b'changed')
    with pytest.raises(ValueError, match='inventory'):
        installer.install_simulated(root, backup, changes, authorize=True)
    assert (root / RENDERER).read_bytes() == OLD
    assert list(backup.parent.iterdir()) == [backup]


def test_unexpected_hook(tmp_path):
    root, backup, changes = fixture(tmp_path, with_hook=False)
    path = root / HOOK
    path.parent.mkdir(parents=True)
    path.write_bytes(OLD)
    with pytest.raises(ValueError, match='inventory'):
        installer.install_simulated(root, backup, changes, authorize=True)


def test_missing_renderer(tmp_path):
    root, backup, changes = fixture(tmp_path, with_renderer=False, with_hook=False)
    installer.install_simulated(root, backup, changes, authorize=True)
    assert (root / RENDERER).read_bytes() == NEW
    assert not (root / HOOK).exists()


def test_partial_install(tmp_path, monkeypatch):
    root, backup, changes = fixture(tmp_path)
    replace = installer._replace
    def fail(path, artifact):
        if path == root / HOOK:
            raise OSError('simulated failure')
        replace(path, artifact)
    monkeypatch.setattr(installer, '_replace', fail)
    with pytest.raises(OSError, match='simulated'):
        installer.install_simulated(root, backup, changes, authorize=True)
    assert (root / RENDERER).read_bytes() == NEW
    assert (root / HOOK).read_bytes() == OLD
    assert state(backup)['status'] == 'installing'
    assert verify_backup(backup)


def test_symlink_ancestor(tmp_path):
    root, backup, changes = fixture(tmp_path)
    parent = (root / RENDERER).parent
    moved = tmp_path / 'outside'
    parent.rename(moved)
    parent.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ValueError, match='unsafe system directory'):
        installer.install_simulated(root, backup, changes, authorize=True)
    assert (moved / 'sonoscdplayer-shutdown-display').read_bytes() == OLD


def test_host_root_rejected(tmp_path):
    with pytest.raises(ValueError, match='simulated root'):
        installer.install_simulated('/', tmp_path, (), authorize=True)


def test_replacement_changed(tmp_path):
    from dataclasses import replace
    root, backup, changes = fixture(tmp_path)
    changes[0] = replace(changes[0], replacement=b'\x7fELFother')
    with pytest.raises(ValueError, match='replacement'):
        installer.install_simulated(root, backup, changes, authorize=True)
    assert list(backup.parent.iterdir()) == [backup]


def test_explicit_boolean_authorization(tmp_path):
    root, backup, changes = fixture(tmp_path)
    with pytest.raises(ValueError, match='boolean'):
        installer.install_simulated(root, backup, changes, authorize=1)
    assert (root / RENDERER).read_bytes() == OLD


def test_competing_install(tmp_path):
    import fcntl
    root, backup, changes = fixture(tmp_path)
    fd = os.open(backup.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            installer.install_simulated(root, backup, changes, authorize=True)
    finally:
        os.close(fd)
    assert list(backup.parent.iterdir()) == [backup]


def test_other_journal_blocks_install(tmp_path):
    root, backup, changes = fixture(tmp_path)
    (backup.parent / 'other.state.json').write_text('{}')
    with pytest.raises(ValueError, match='recovery'):
        installer.install_simulated(root, backup, changes, authorize=True)
    assert (root / RENDERER).read_bytes() == OLD


def test_failed_intent_sync_prevents_target_writes(tmp_path, monkeypatch):
    root, backup, changes = fixture(tmp_path)
    def fail(path):
        raise OSError('simulated sync failure')
    monkeypatch.setattr(installer, '_sync_dir', fail)
    with pytest.raises(OSError, match='sync failure'):
        installer.install_simulated(root, backup, changes, authorize=True)
    assert (root / RENDERER).read_bytes() == OLD
    assert state(backup)['status'] == 'installing'


def test_unchanged_guarded_hook(tmp_path):
    root, parent, changes = setup(tmp_path)
    root.chmod(0o700)
    hook = root / HOOK
    hook.write_bytes(changes[1].replacement)
    from hashlib import sha256
    changes = changes[:1]
    backup = create_backup(root, parent, changes,
                           reviewed_unchanged={HOOK: sha256(hook.read_bytes()).hexdigest()})
    before = hook.stat().st_ino
    installer.install_simulated(root, backup, changes, authorize=True)
    assert hook.stat().st_ino == before
    assert HOOK in state(backup)['replacements']
