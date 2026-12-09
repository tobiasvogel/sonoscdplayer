"""Headless tests of the wizard's cold-switch orchestration."""
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import configure_display_switch as wizard


@dataclass(frozen=True)
class Pins:
    controller: str = 'ssd1327'
    interface: str = 'spi'
    spi_bus: int = 0
    spi_device: int = 0
    dc_pin: int = 25
    rst_pin: int = 24


@pytest.fixture
def case(tmp_path, monkeypatch):
    player = tmp_path / 'player.toml'
    raw = '[display]\ncontroller="ssd1327"\n'
    player.write_text(raw)
    interface = tmp_path / 'interface.toml'
    interface.write_text('[gpio]\nnumbering="BCM"\n')
    old = SimpleNamespace(phase='confirmed', confirmed=Pins())
    candidate = Pins(controller='ssd1351')
    prepared = SimpleNamespace(phase='prepared', confirmed=old.confirmed, candidate=candidate)
    events = []
    store = Mock()
    store.load.return_value = old
    coordinator = Mock(paths={'player_config': player})
    coordinator.prepare.return_value = prepared
    adapter = Mock(coordinator=coordinator, store=store)
    @contextmanager
    def lock(_):
        events.append('lock')
        try:
            yield
        finally:
            events.append('unlock')
    def arm(state):
        assert state is prepared
        assert events == ['lock']
        events.append('arm')
    adapter._arm_locked.side_effect = arm
    audit = Mock(return_value=('  Pin audit: NO KNOWN CONFLICTS',))
    monkeypatch.setattr(wizard.display_preflight, 'preflight_lines', audit)
    confirm = Mock(return_value=True)
    busy = Mock(return_value=None)
    def run(**kwargs):
        options = dict(lock=lock, busy_reason=busy, confirm=confirm, out=lambda _: None)
        options.update(kwargs)
        return wizard.switch(adapter, raw, interface, candidate, **options)
    return SimpleNamespace(run=run, player=player, interface=interface, raw=raw,
                           old=old, candidate=candidate, prepared=prepared, store=store,
                           coordinator=coordinator, adapter=adapter, events=events,
                           audit=audit, confirm=confirm, busy=busy)


def test_explicit_confirmation_arms_inside_lock(case):
    assert case.run() == 0
    case.coordinator.prepare.assert_called_once_with(case.old, case.candidate, splash_assembler=None)
    case.confirm.assert_called_once()
    assert case.events == ['lock', 'arm', 'unlock']
    assert case.player.read_text() == case.raw
    case.coordinator.cancel.assert_not_called()


@pytest.mark.parametrize('answer', [False, None, 'yes'])
def test_decline_cancels(case, answer):
    case.confirm.return_value = answer
    assert case.run() == 0
    case.coordinator.cancel.assert_called_once_with(case.prepared)
    case.adapter._arm_locked.assert_not_called()


@pytest.mark.parametrize('error', [EOFError, KeyboardInterrupt])
def test_interrupt_confirmation_cancels(case, error):
    case.confirm.side_effect = error
    assert case.run() == 0
    case.coordinator.cancel.assert_called_once_with(case.prepared)
    case.adapter._arm_locked.assert_not_called()


@pytest.mark.parametrize('line', ['  CONFLICT: pin overlap', '  UNKNOWN: missing mapping'])
def test_pin_audit_blocks_preparation(case, line):
    case.audit.return_value = (line,)
    with pytest.raises(ValueError, match='pin conflicts'):
        case.run()
    case.coordinator.prepare.assert_not_called()
    case.adapter._arm_locked.assert_not_called()


@pytest.mark.parametrize('phase', ['prepared', 'armed', 'pending_confirmation', 'rollback_required', 'restored'])
def test_open_transition_is_not_overwritten(case, phase):
    case.store.load.return_value = SimpleNamespace(phase=phase)
    with pytest.raises(ValueError, match='confirmed display'):
        case.run()
    case.coordinator.prepare.assert_not_called()


def test_busy_player_blocks_preparation(case):
    case.busy.return_value = 'playing'
    with pytest.raises(ValueError, match='Stop playback'):
        case.run()
    case.coordinator.prepare.assert_not_called()


def test_player_becomes_busy(case):
    case.busy.side_effect = [None, 'playing']
    with pytest.raises(ValueError, match='Cannot arm'):
        case.run()
    case.coordinator.cancel.assert_called_once_with(case.prepared)
    case.adapter._arm_locked.assert_not_called()


@pytest.mark.parametrize('file', ['player', 'interface'])
def test_config_changed_during_confirmation(case, file):
    def change():
        getattr(case, file).write_text('# changed\n')
        return True
    case.confirm.side_effect = change
    with pytest.raises(ValueError, match='Configuration changed'):
        case.run()
    case.coordinator.cancel.assert_called_once_with(case.prepared)
    case.adapter._arm_locked.assert_not_called()


def test_stale_wizard_rejected(case):
    case.player.write_text('# changed\n')
    with pytest.raises(ValueError, match='reopen the wizard'):
        case.run()
    case.coordinator.prepare.assert_not_called()


def test_build_failure_cancels_prepared_record(case):
    case.coordinator.prepare.side_effect = ValueError('build failed')
    case.store.load.side_effect = [case.old, case.prepared]
    with pytest.raises(ValueError, match='build failed'):
        case.run()
    case.coordinator.cancel.assert_called_once_with(case.prepared)
    case.adapter._arm_locked.assert_not_called()


def test_arm_failure_never_cancels_or_retries(case):
    case.adapter._arm_locked.side_effect = ValueError('poweroff failed')
    with pytest.raises(ValueError, match='poweroff failed'):
        case.run()
    case.adapter._arm_locked.assert_called_once_with(case.prepared)
    case.coordinator.cancel.assert_not_called()
