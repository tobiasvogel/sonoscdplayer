"""Installed config swaps must respect the existing display runtime lock."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest

from tools import apply_display_config, config_swap, setup_preflight
from tools import display_transition_runtime as runtime
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore


@pytest.fixture
def installed(tmp_path, monkeypatch):
    config = tmp_path / 'etc'
    config.mkdir()
    monkeypatch.setenv('SONOSCDPLAYER_CONFIG_DIR', str(config))
    directory = tmp_path / 'state'
    directory.mkdir(mode=0o700)
    monkeypatch.setattr(setup_preflight, 'DISPLAY_STATE', str(directory))
    preflight = Mock(return_value='guarded')
    monkeypatch.setattr(setup_preflight, 'display_maintenance_mode', preflight)
    store = TransitionStore(directory)
    initial = store.initialize(DisplayPins())
    player = config / 'player.toml'
    player.write_text('[display]\ncontroller="ssd1327"\n[streaming]\nmax_buffer_mib=32\n')
    interface = config / 'interface.toml'
    interface.write_text('[gpio]\nnumbering="BCM"\n')
    ui = config / 'ui.toml'
    ui.write_text('[ui]\nlanguage="en"\n')
    proposed = tmp_path / 'candidate.toml'
    run = Mock(return_value=SimpleNamespace(returncode=0))
    read_state = Mock(return_value=None)
    def apply(path, data, *, preview=False, force=False):
        proposed.write_text(data)
        return config_swap.swap(path, proposed, services=['sonoscdplayer-player.service'],
                                apply=not preview, force=force, run=run,
                                read_state=read_state, sleep=lambda _: None)
    return SimpleNamespace(store=store, state=initial, player=player, interface=interface,
                           ui=ui, run=run, read_state=read_state, preflight=preflight,
                           apply=apply, proposed=proposed)


def make_phase(case, phase):
    boot = str(uuid.uuid4())
    state = case.store.prepare(case.state, DisplayPins(controller='ssd1351'), boot_id=boot)
    if phase == 'prepared':
        return state
    state = case.store.arm(state, boot_id=boot)
    if phase == 'armed':
        return state
    state = case.store.observe_boot(state, boot_id=str(uuid.uuid4()), now_ns=1, timeout_ns=100)
    if phase == 'pending_confirmation':
        return state
    state = case.store.request_rollback(state, boot_id=state.boot_id)
    if phase == 'rollback_required':
        return state
    return case.store.mark_restored(state, boot_id=state.boot_id)


@pytest.mark.parametrize('phase', ['prepared', 'armed', 'pending_confirmation', 'rollback_required', 'restored'])
@pytest.mark.parametrize('name', ['player', 'interface', 'ui'])
def test_open_transition_blocks_configuration_changes(installed, phase, name):
    case = installed
    state = make_phase(case, phase)
    path = getattr(case, name)
    original = path.read_bytes()
    with pytest.raises(config_swap.SwapError, match='transition'):
        case.apply(path, '[test]\nchanged=true\n', force=True)
    assert path.read_bytes() == original
    assert case.store.load() == state
    case.run.assert_not_called()
    case.read_state.assert_not_called()
    assert not list(path.parent.glob('*.bak-*'))


def test_normal_player_settings_keep_runtime_lock(installed):
    case = installed
    def run(*args, **kwargs):
        with pytest.raises(TransitionError, match='already running'):
            with runtime.runtime_lock(case.store):
                pytest.fail('configuration swap did not hold runtime lock')
        return SimpleNamespace(returncode=0)
    case.run.side_effect = run
    changed = case.player.read_text().replace('max_buffer_mib=32', 'max_buffer_mib=64')
    assert case.apply(case.player, changed) == 0
    assert case.player.read_text() == changed
    assert case.store.load() == case.state
    assert case.run.call_count == 3
    with runtime.runtime_lock(case.store):
        pass


@pytest.mark.parametrize('display', ['controller="ssd1351"', 'contrast=64', 'dc_pin=12'])
def test_direct_display_edit_refused(installed, display):
    with pytest.raises(config_swap.SwapError, match='direct display edits'):
        installed.apply(installed.player, '[display]\n' + display + '\n')
    installed.run.assert_not_called()


def test_exitrd_change_refused(installed):
    with pytest.raises(config_swap.SwapError, match='exitrd'):
        installed.apply(installed.player, '[service]\nexperimental_safe_screen=true\n')
    installed.run.assert_not_called()


def test_busy_runtime_lock_refuses_before_service_operations(installed):
    case = installed
    with runtime.runtime_lock(case.store):
        with pytest.raises(config_swap.SwapError, match='already running'):
            case.apply(case.player, '[streaming]\nmax_buffer_mib=64\n')
    case.run.assert_not_called()


def test_preview_works_in_recovery(installed):
    case = installed
    state = make_phase(case, 'restored')
    old = case.player.read_bytes()
    assert case.apply(case.player, '[streaming]\nmax_buffer_mib=64\n', preview=True) == 0
    assert case.store.load() == state
    assert case.player.read_bytes() == old
    case.preflight.assert_not_called()
    case.run.assert_not_called()


def test_non_installed_file_not_guarded(installed, tmp_path):
    case = installed
    make_phase(case, 'restored')
    other = tmp_path / 'development.toml'
    other.write_text('version=1\n')
    assert case.apply(other, 'version=2\n') == 0
    assert other.read_text() == 'version=2\n'
    case.preflight.assert_not_called()


def test_legacy_screen_apply_blocked_before_stop(installed):
    case = installed
    with pytest.raises(ValueError, match='display switch wizard'):
        apply_display_config.apply_config(case.player, apply=True, run=case.run)
    case.run.assert_not_called()
    assert len(apply_display_config.apply_config(case.player, run=case.run)) == 3
    case.run.assert_not_called()


def test_missing_state_preflight_refusal(installed, monkeypatch, tmp_path):
    monkeypatch.setattr(setup_preflight, 'DISPLAY_STATE', str(tmp_path / 'missing'))
    installed.preflight.side_effect = ValueError('Display transition installation has no state')
    with pytest.raises(config_swap.SwapError, match='no state'):
        installed.apply(installed.player, '[streaming]\nmax_buffer_mib=64\n')
    installed.run.assert_not_called()


def test_ordinary_installation_unchanged(installed, monkeypatch, tmp_path):
    monkeypatch.setattr(setup_preflight, 'DISPLAY_STATE', str(tmp_path / 'missing'))
    installed.preflight.return_value = 'ordinary'
    assert installed.apply(installed.player, '[display]\ncontroller="ssd1351"\n') == 0
    installed.run.reset_mock()
    apply_display_config.apply_config(installed.player, apply=True, run=installed.run)
    assert installed.run.call_count == 3
