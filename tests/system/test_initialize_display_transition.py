"""Explicit first-time initialization; no service or hardware access."""
from dataclasses import replace
from unittest.mock import Mock
import uuid

import pytest

from tools import display_transition_runtime as runtime
from sonoscdplayer.hardware.displays.pins import load_display_pins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore


@pytest.fixture
def installation(tmp_path):
    player = tmp_path / 'player.toml'
    player.write_text('[display]\ncontroller = "ssd1351"\nrotation = 90\n')
    return TransitionStore(tmp_path / 'transition'), player


def test_initialize_records_installed_config_only(installation, monkeypatch):
    store, player = installation
    before = player.read_bytes()
    for name in ('DisplayCoordinator', 'TrialProcess'):
        monkeypatch.setattr(runtime, name, Mock(side_effect=AssertionError('unexpected runtime action')))
    monkeypatch.setattr(runtime.services, 'ServiceGate',
                        Mock(side_effect=AssertionError('unexpected service action')))
    state = runtime.initialize_confirmed(store, player)
    assert state.phase == 'confirmed'
    assert state.confirmed == load_display_pins(player)
    assert store.load() == state
    assert player.read_bytes() == before
    assert store.directory.stat().st_mode & 0o777 == 0o700
    assert (store.directory / 'transition.json').stat().st_mode & 0o777 == 0o600
    assert {p.name for p in store.directory.iterdir()} == {
        'runtime.lock', 'transition.lock', 'transition.json'}


@pytest.mark.parametrize('pending', [False, True])
def test_existing_state_never_replaced(installation, pending):
    store, player = installation
    state = runtime.initialize_confirmed(store, player)
    if pending:
        candidate = replace(state.confirmed, controller='ssd1327', rotation=0)
        state = store.prepare(state, candidate, boot_id=str(uuid.uuid4()))
    before = (store.directory / 'transition.json').read_bytes()
    with pytest.raises(TransitionError, match='already exists'):
        runtime.initialize_confirmed(store, player)
    assert store.load() == state
    assert (store.directory / 'transition.json').read_bytes() == before


@pytest.mark.parametrize('name', ['backup-old', 'stage-old', 'trial-ready-old'])
def test_missing_state_with_transition_artifacts_requires_recovery(installation, name):
    store, player = installation
    store.directory.mkdir(mode=0o700)
    artifact = store.directory / name
    artifact.touch()
    with pytest.raises(TransitionError, match='require recovery'):
        runtime.initialize_confirmed(store, player)
    assert store.load() is None and artifact.exists()


def test_corrupt_record_is_not_reinitialized(installation):
    store, player = installation
    runtime.initialize_confirmed(store, player)
    record = store.directory / 'transition.json'
    record.write_bytes(b'broken')
    with pytest.raises(TransitionError):
        runtime.initialize_confirmed(store, player)
    assert record.read_bytes() == b'broken'


@pytest.mark.parametrize('invalid', [None, '[display\n', '[display]\ncontroller = "unknown"\n'])
def test_missing_or_invalid_configuration_does_not_create_state(installation, invalid):
    store, player = installation
    if invalid is None:
        player.unlink()
    else:
        player.write_text(invalid)
    with pytest.raises((OSError, ValueError)):
        runtime.initialize_confirmed(store, player)
    assert store.load() is None


def test_initialization_cannot_race_runtime(installation):
    store, player = installation
    store.directory.mkdir(mode=0o700)
    with runtime.runtime_lock(store):
        with pytest.raises(TransitionError, match='already running'):
            runtime.initialize_confirmed(store, player)
    assert store.load() is None


def test_cli_initialization_is_separate_from_boot(installation, monkeypatch):
    from sonoscdplayer.system import config_paths

    store, player = installation
    monkeypatch.setattr(runtime, 'STATE_DIRECTORY', store.directory)
    monkeypatch.setattr(config_paths, 'player_config', lambda: player)
    monkeypatch.setattr(runtime.os, 'geteuid', lambda: 0)
    initialize = Mock()
    monkeypatch.setattr(runtime, 'initialize_confirmed', initialize)
    monkeypatch.setattr(runtime, 'TrialProcess', Mock(side_effect=AssertionError('unexpected boot')))
    assert runtime.main(['--initialize-confirmed']) == 0
    assert initialize.call_args.args[0].directory == store.directory
    assert initialize.call_args.args[1] == player
    initialize.reset_mock()
    for args in (['--boot'], ['--initialize-confirmed', '--boot'],
                 ['--initialize-confirmed', '--trial-python', '/usr/bin/python3']):
        with pytest.raises(SystemExit):
            runtime.main(args)
    initialize.assert_not_called()


def test_cli_initialization_requires_root(monkeypatch):
    monkeypatch.setattr(runtime.os, 'geteuid', lambda: 1000)
    initialize = Mock()
    monkeypatch.setattr(runtime, 'initialize_confirmed', initialize)
    with pytest.raises(SystemExit):
        runtime.main(['--initialize-confirmed'])
    initialize.assert_not_called()
