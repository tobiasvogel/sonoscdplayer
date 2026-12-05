"""Offline deployment tests; no installed units, root commands or hardware."""
import os
import stat

import pytest

from tools import install_display_transition as installer


@pytest.fixture
def export(tmp_path):
    source = tmp_path / 'export'
    for name in installer.REQUIRED:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name + '\n')
    return source


@pytest.fixture
def simulated_root(monkeypatch, tmp_path):
    # CI is unprivileged and pytest's temporary tree is below /tmp. Emulate
    # administrator ownership only, preserving actual filesystem operations.
    original = installer._ancestors
    monkeypatch.setattr(installer.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(installer, '_trusted', lambda info: None)
    monkeypatch.setattr(installer, '_ancestors',
                        lambda path, *, trusted: original(path, trusted=False))
    return tmp_path / 'deployment'


def test_preview_is_read_only(export, tmp_path, capsys, monkeypatch):
    destination = tmp_path / 'deployment'
    monkeypatch.setattr(installer, 'DESTINATION', destination)
    assert installer.main(['--source', str(export)]) == 0
    assert installer.digest(installer.plan(export)) in capsys.readouterr().out
    assert not destination.exists()


def test_digest_changes_with_payload_and_executable_bit(export):
    before = installer.digest(installer.plan(export))
    path = export / installer.REQUIRED[0]
    path.chmod(0o755)
    second = installer.digest(installer.plan(export))
    assert before != second
    path.write_text('changed')
    assert installer.digest(installer.plan(export)) != second


@pytest.mark.parametrize('kind', ['symlink', 'directory_symlink', 'hardlink', 'fifo', 'cache'])
def test_unsafe_export_entries(export, tmp_path, kind):
    path = export / 'tools/extra'
    if kind == 'symlink':
        path.symlink_to(export / installer.REQUIRED[0])
    elif kind == 'directory_symlink':
        path.symlink_to(export / 'src', target_is_directory=True)
    elif kind == 'hardlink':
        os.link(export / installer.REQUIRED[0], path)
    elif kind == 'fifo':
        os.mkfifo(path)
    else:
        (export / 'tools/__pycache__').mkdir()
    with pytest.raises(ValueError):
        installer.plan(export)


def test_missing_required_file(export):
    (export / installer.REQUIRED[0]).unlink()
    with pytest.raises(ValueError, match='incomplete'):
        installer.plan(export)


def test_rejects_oversized_file(export, monkeypatch):
    monkeypatch.setattr(installer, 'MAX_FILE', 1)
    with pytest.raises(ValueError, match='oversized'):
        installer.plan(export)


def test_install_exact_bundle(export, simulated_root):
    expected = installer.plan(export)
    destination = installer.install(export, simulated_root, installer.digest(expected))
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    assert (destination / installer.MANIFEST).read_bytes() == installer.manifest(expected)
    for entry in expected:
        path = destination / entry.name
        assert path.read_bytes() == entry.data
        assert stat.S_IMODE(path.stat().st_mode) == entry.mode
    assert not (destination / 'venv').exists()
    assert not list(destination.parent.glob('.display-admin-*'))


def test_changed_source_refused(export, simulated_root):
    expected = installer.digest(installer.plan(export))
    (export / installer.REQUIRED[0]).write_text('changed')
    with pytest.raises(ValueError, match='differs'):
        installer.install(export, simulated_root, expected)
    assert not simulated_root.exists()


@pytest.mark.parametrize('existing', ['directory', 'dangling_symlink'])
def test_existing_destination_refused(export, simulated_root, existing):
    if existing == 'directory':
        simulated_root.mkdir()
        (simulated_root / 'keep').write_text('keep')
    else:
        simulated_root.symlink_to(simulated_root.parent / 'absent')
    with pytest.raises(FileExistsError):
        installer.install(export, simulated_root, installer.digest(installer.plan(export)))
    if existing == 'directory':
        assert (simulated_root / 'keep').read_text() == 'keep'
    else:
        assert simulated_root.is_symlink()


def test_failed_write_leaves_no_destination(export, simulated_root, monkeypatch):
    def fail(*args):
        raise OSError('simulated write failure')
    monkeypatch.setattr(installer, '_write', fail)
    with pytest.raises(OSError, match='simulated'):
        installer.install(export, simulated_root, installer.digest(installer.plan(export)))
    assert not simulated_root.exists()
    assert not list(simulated_root.parent.glob('.display-admin-*'))


def test_unprivileged_apply_refused(export, tmp_path, monkeypatch):
    monkeypatch.setattr(installer.os, 'geteuid', lambda: 1000)
    with pytest.raises(PermissionError):
        installer.install(export, tmp_path / 'destination', installer.digest(installer.plan(export)))


def test_untrusted_mode_and_owner():
    from types import SimpleNamespace
    for owner, mode in ((1000, 0o755), (0, 0o775), (0, 0o757), (0, 0o4755)):
        with pytest.raises(ValueError):
            installer._trusted(SimpleNamespace(st_uid=owner, st_mode=mode))
    installer._trusted(SimpleNamespace(st_uid=0, st_mode=0o755))


def test_apply_requires_digest(export):
    with pytest.raises(SystemExit) as exc:
        installer.main(['--source', str(export), '--apply'])
    assert exc.value.code == 2


def test_corrupted_staged_file_not_published(export, simulated_root, monkeypatch):
    original = installer._write

    def corrupt(path, data, mode):
        original(path, data, mode)
        if path.name == 'display_transition_runtime.py':
            path.write_bytes(b'corrupted')

    monkeypatch.setattr(installer, '_write', corrupt)
    with pytest.raises(ValueError, match='read-back'):
        installer.install(export, simulated_root, installer.digest(installer.plan(export)))
    assert not simulated_root.exists()
    assert not list(simulated_root.parent.glob('.display-admin-*'))
