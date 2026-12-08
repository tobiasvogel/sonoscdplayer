"""Recovery policy and sync cadence with real state and no hardware or systemd I/O."""
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
import uuid

import pytest

from tools import display_transition_runtime as runtime
from tools import monitor_display_transition as monitor
from tools.coordinate_display_transition import BootResult
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore


@pytest.fixture
def pending(tmp_path):
    directory = tmp_path / 'state'
    directory.mkdir(mode=0o700)
    store = TransitionStore(directory)
    old = store.initialize(DisplayPins())
    boot = str(uuid.uuid4())
    prepared = store.prepare(old, replace(old.confirmed, controller='ssd1351'), boot_id=boot)
    armed = store.arm(prepared, boot_id=boot)
    state = store.observe_boot(armed, boot_id=str(uuid.uuid4()), now_ns=100, timeout_ns=100)
    return store, state


def restored(pending):
    store, state = pending
    state = store.request_rollback(state, boot_id=state.boot_id)
    return store.mark_restored(state, boot_id=state.boot_id)


@pytest.mark.parametrize('status,reason', [('failed', 'failed'), ('exited', 'exited'),
    ('timed_out', 'timed_out'), ('invalid', 'invalid_result'), ('passed', 'finalizer_unavailable')])
def test_trial_error_enters_headless_recovery(pending, monkeypatch, status, reason):
    store, state = pending
    events = []
    # Artifact recovery is covered separately by the existing integration tests.
    monkeypatch.setattr(monitor.activation, 'verify_trial_ready', lambda *a, **kw: None)

    def restore(actual_store, expected, *, boot_id, display_quiesced, **paths):
        assert actual_store is store and expected.phase == 'rollback_required'
        assert display_quiesced and events[-1] == 'quiesce'
        events.append('restore')
        return store.mark_restored(expected, boot_id=boot_id)

    monkeypatch.setattr(monitor.recovery, 'restore_for_shutdown', restore)
    result = monitor.monitor_trial(store, state, boot_id=state.boot_id,
        player_config=Path('player.toml'), boot_directory=Path('boot'), system_root=Path('.'),
        start_trial=lambda: events.append('start') or True,
        poll_trial=lambda: status, quiesce=lambda: events.append('quiesce') or True,
        clock=lambda: 100)
    assert result.action == 'headless_recovery' and result.reason == reason
    assert result.state == store.load() and result.state.phase == 'restored'
    assert events == ['start', 'quiesce', 'restore']


@pytest.mark.parametrize('new_boot', [False, True])
def test_restored_never_starts_trial_again(pending, new_boot):
    store, _ = pending
    state = restored(pending)
    unexpected = Mock(side_effect=AssertionError('unexpected trial'))
    quiesce = Mock(return_value=True)
    result = monitor.monitor_trial(store, state,
        boot_id=str(uuid.uuid4()) if new_boot else state.boot_id,
        player_config=Path('player.toml'), boot_directory=Path('boot'), system_root=Path('.'),
        start_trial=unexpected, poll_trial=unexpected, quiesce=quiesce)
    assert result.action == ('return_verification_required' if new_boot else 'headless_recovery')
    assert result.state == store.load() == state
    unexpected.assert_not_called()
    assert quiesce.call_count == (0 if new_boot else 1)


@pytest.mark.parametrize('action', ['headless_recovery', 'return_verification_required'])
def test_sync_immediate_then_every_two_seconds_without_locks(pending, action):
    store, _ = pending
    state = restored(pending)
    calls = []

    def sync():
        # The administrative path must be able to acquire all three locks.
        with runtime.runtime_lock(store), monitor.coordinator_lock(store), store._locked():
            calls.append('sync')

    def sleep(seconds):
        with runtime.runtime_lock(store), monitor.coordinator_lock(store):
            calls.append(seconds)
            if calls.count('sync') == 3:
                store.finish_restore(state, boot_id=str(uuid.uuid4()))

    runtime.sync_during_recovery(store, BootResult(action, state), sync=sync, sleep=sleep)
    assert calls == ['sync', 2, 'sync', 2, 'sync', 2]
    assert store.load().phase == 'confirmed'


@pytest.mark.parametrize('action', ['normal_ready', 'preparation_pending', 'confirmed',
                                   'initial_configuration_required', 'armed_shutdown_required'])
def test_no_sync_outside_recovery(pending, action):
    store, state = pending
    unexpected = Mock(side_effect=AssertionError('unexpected sync or sleep'))
    runtime.sync_during_recovery(store, BootResult(action, state), sync=unexpected, sleep=unexpected)
    unexpected.assert_not_called()


def test_stale_recovery_result_does_not_sync(pending):
    store, _ = pending
    state = restored(pending)
    store.finish_restore(state, boot_id=str(uuid.uuid4()))
    unexpected = Mock(side_effect=AssertionError('stale recovery result'))
    runtime.sync_during_recovery(store, BootResult('headless_recovery', state),
                                 sync=unexpected, sleep=unexpected)
    unexpected.assert_not_called()


def test_failed_rollback_is_not_reported_as_restored(pending, monkeypatch):
    store, state = pending
    monkeypatch.setattr(monitor.activation, 'verify_trial_ready', lambda *a, **kw: None)
    monkeypatch.setattr(monitor.recovery, 'restore_for_shutdown',
                        Mock(side_effect=OSError('restore failed')))
    with pytest.raises(OSError, match='restore failed'):
        monitor.monitor_trial(store, state, boot_id=state.boot_id,
            player_config=Path('player.toml'), boot_directory=Path('boot'), system_root=Path('.'),
            start_trial=lambda: True, poll_trial=lambda: 'failed', quiesce=lambda: True,
            clock=lambda: 100)
    assert store.load().phase == 'rollback_required'


def test_recovery_unit_has_no_runtime_deadline():
    unit = runtime.GATE_SOURCE / 'sonoscdplayer-display-transition.service'
    text = unit.read_text()
    assert '\nType=exec\n' in text
    assert '\nRuntimeMaxSec=' not in text
    assert '\nKillMode=control-group\n' in text
    assert '\nRestart=on-failure\n' in text
