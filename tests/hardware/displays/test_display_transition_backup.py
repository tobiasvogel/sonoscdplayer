"""Offline snapshot tests; never touch the installed system."""
from dataclasses import replace
import json
import os
from pathlib import Path
import uuid

import pytest

from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore
from sonoscdplayer.hardware.displays import transition_backup as backup


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / 'system'
    boot = root / 'boot/firmware'
    boot.mkdir(parents=True)
    player = root / 'etc/sonoscdplayer/player.toml'
    player.parent.mkdir(parents=True)
    player.write_text('# preserve comments\n[streaming]\nmax_buffer_mib = 16\n[display]\ncontroller = "ssd1327"\n')
    (boot / 'config.txt').write_text('# original boot configuration\n')
    store_dir = tmp_path / 'state'
    store_dir.mkdir(mode=0o700)
    store = TransitionStore(store_dir)
    original = DisplayPins()
    state = store.prepare(store.initialize(original), replace(original, controller='ssd1351'),
                          boot_id=str(uuid.uuid4()))
    return store_dir, state, player, boot, root


def create(installation):
    directory, state, player, boot, root = installation
    return backup.create_snapshot(directory, state, player_config=player,
                                  boot_directory=boot, system_root=root)


def add_file(root, name, contents):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    return path


def verify(installation):
    return backup.verify_snapshot(*installation[:2])


def test_complete_snapshot_preserves_bytes_and_metadata(installation):
    directory, state, player, boot, root = installation
    files = {'player.toml': player, 'boot-config.txt': boot / 'config.txt',
             'boot-display.bin': add_file(boot, 'display.bin', b'\x00splash'),
             'boot-ssd1327.bin': add_file(boot, 'ssd1327.bin', b'legacy'),
             'shutdown-display': add_file(root, backup.SHUTDOWN_DISPLAY, b'\x7fELF'),
             'hook-sonoscdplayer-final-screen': add_file(root, backup.HOOK_DIRECTORY / 'sonoscdplayer-final-screen', b'\x7fELFhook'),
             'hook-sonoscdplayer-script': add_file(root, backup.HOOK_DIRECTORY / 'sonoscdplayer-script', b'#!/bin/sh\n')}
    files['shutdown-display'].chmod(0o755)
    unrelated = add_file(root, backup.HOOK_DIRECTORY / 'other-hook', b'other')
    before = {name: (path.read_bytes(), path.stat().st_mode) for name, path in files.items()}
    snapshot = create(installation)
    manifest = verify(installation)
    assert manifest['transition_id'] == state.transition_id
    assert manifest['confirmed']['controller'] == 'ssd1327'
    assert set(manifest['files']) == set(files)
    assert manifest['files']['shutdown-display']['mode'] == 0o755
    assert snapshot.stat().st_mode & 0o777 == 0o700
    for name, path in files.items():
        assert (path.read_bytes(), path.stat().st_mode) == before[name]
        assert (snapshot / name).read_bytes() == before[name][0]
        assert (snapshot / name).stat().st_mode & 0o777 == 0o600
    assert unrelated.read_bytes() == b'other'
    assert TransitionStore(directory).load() == state


def test_optional_absences_are_explicit(installation):
    snapshot = create(installation)
    entries = verify(installation)['files']
    for name in ('boot-display.bin', 'boot-ssd1327.bin', 'shutdown-display'):
        assert entries[name] is None
        assert not (snapshot / name).exists()


@pytest.mark.parametrize('source', ['player.toml', 'config.txt'])
def test_missing_required_source_leaves_no_snapshot(installation, source):
    directory, _, player, boot, _ = installation
    (player if source == 'player.toml' else boot / source).unlink()
    with pytest.raises(TransitionError, match='missing'):
        create(installation)
    assert not list(directory.glob('*backup-*'))


def test_config_must_match_confirmed_display(installation):
    installation[2].write_text('[display]\ncontroller = "ssd1351"\n')
    with pytest.raises(TransitionError, match='differs'):
        create(installation)


@pytest.mark.parametrize('name', [backup.EXITRD, Path('run/initramfs/shutdown'),
                                  Path('etc/systemd/system/sonoscdplayer-exitrd.service')])
def test_experimental_exitrd_refused(installation, name):
    add_file(installation[4], name, b'experimental')
    with pytest.raises(TransitionError, match='exitrd'):
        create(installation)


def test_experimental_config_flag_refused(installation):
    player = installation[2]
    player.write_text(player.read_text() + '\n[service]\nexperimental_safe_screen = true\n')
    with pytest.raises(TransitionError, match='exitrd'):
        create(installation)


def test_duplicate_snapshot_refused(installation):
    original = create(installation)
    with pytest.raises(TransitionError, match='already exists'):
        create(installation)
    assert verify(installation)
    assert original.exists()


def test_symlink_source_refused(installation):
    (installation[3] / 'display.bin').symlink_to(installation[2])
    with pytest.raises(OSError):
        create(installation)


def test_unsafe_directory_refused(installation):
    installation[0].chmod(0o755)
    with pytest.raises(TransitionError, match='unsafe'):
        create(installation)


def test_nonprepared_state_refused(installation):
    directory, state, player, boot, root = installation
    store = TransitionStore(directory)
    armed = store.arm(state, boot_id=state.boot_id)
    with pytest.raises(TransitionError, match='prepared'):
        backup.create_snapshot(directory, armed, player_config=player,
                               boot_directory=boot, system_root=root)


def test_corrupted_payload_refused(installation):
    snapshot = create(installation)
    (snapshot / 'boot-config.txt').write_bytes(b'corrupt')
    with pytest.raises(TransitionError, match='checksum'):
        verify(installation)


def test_unexpected_payload_refused(installation):
    snapshot = create(installation)
    (snapshot / 'extra').write_bytes(b'extra')
    with pytest.raises(TransitionError, match='unexpected'):
        verify(installation)


def test_manifest_identity_refused(installation):
    snapshot = create(installation)
    path = snapshot / 'manifest.json'
    data = json.loads(path.read_text())
    data['transition_id'] = str(uuid.uuid4())
    path.write_text(json.dumps(data))
    with pytest.raises(TransitionError, match='does not match'):
        verify(installation)


def test_failed_write_never_publishes_partial_snapshot(installation, monkeypatch):
    real = backup._write_file
    def fail(path, data):
        if path.name == 'manifest.json':
            raise OSError('simulated write failure')
        real(path, data)
    monkeypatch.setattr(backup, '_write_file', fail)
    with pytest.raises(OSError, match='simulated'):
        create(installation)
    assert not list(installation[0].glob('*backup-*'))


def test_changed_source_refused(installation, monkeypatch):
    real = backup._record
    player = installation[2]
    count = 0
    def mutate(path, required):
        nonlocal count
        if path == player:
            count += 1
            if count == 2:
                player.write_text(player.read_text() + '\n# changed\n')
        return real(path, required)
    monkeypatch.setattr(backup, '_record', mutate)
    with pytest.raises(TransitionError, match='changed'):
        create(installation)
    assert not list(installation[0].glob('*backup-*'))
