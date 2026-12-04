"""Coordinator integration with real transition primitives and isolated paths."""
from dataclasses import replace
import uuid

import pytest

from test_display_transition_activation import prepared
from test_display_transition_monitor import LocalTrial
from tools import coordinate_display_transition as coordinator
from tools import monitor_display_transition as monitor
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore


def make(prepared, boot_id=None, local=None):
    store, state, paths, *_ = prepared
    local = local or LocalTrial(state)
    return coordinator.DisplayCoordinator(store, boot_id=boot_id or state.boot_id,
                                          clock=local.clock, sleep=local.sleep, **paths)


def arm(prepared):
    local = LocalTrial(prepared[1])
    result = make(prepared).arm_and_poweroff(
        prepared[1], quiesce=local.quiesce,
        show_swap=lambda: local.events.append('swap') or True,
        poweroff=local.poweroff)
    assert local.events == ['quiesce', 'swap', 'poweroff']
    return result.state


def boot(prepared, local, boot_id=None):
    return make(prepared, boot_id or str(uuid.uuid4()), local).boot(
        quiesce=local.quiesce, start_trial=local.start,
        poll_trial=local.poll, poweroff=local.poweroff)


def test_prepared_is_not_activated(prepared):
    local = LocalTrial(prepared[1])
    assert boot(prepared, local).action == 'preparation_pending'
    assert local.events == []


def test_first_install_is_not_initialized(prepared, tmp_path):
    directory = tmp_path / 'fresh'
    directory.mkdir(mode=0o700)
    store = TransitionStore(directory)
    local = LocalTrial(prepared[1])
    c = coordinator.DisplayCoordinator(store, boot_id=prepared[1].boot_id, **prepared[2])
    result = c.boot(quiesce=local.quiesce, start_trial=local.start,
                    poll_trial=local.poll, poweroff=local.poweroff)
    assert result.action == 'initial_configuration_required'
    assert store.load() is None and local.events == []
    with pytest.raises(TransitionError):
        c.prepare(None, prepared[1].candidate)


def test_armed_same_boot_does_not_activate(prepared):
    armed = arm(prepared)
    local = LocalTrial(armed)
    assert boot(prepared, local, armed.boot_id).action == 'armed_shutdown_required'
    assert local.events == ['quiesce']


def test_successful_new_boot_commits_real_finalizer(prepared):
    armed = arm(prepared)
    local = LocalTrial(armed, ['passed'])
    result = boot(prepared, local)
    assert result.action == 'confirmed'
    assert result.state.confirmed == armed.candidate
    assert prepared[0].load() == result.state
    assert not result.adopt_boot_splash
    assert 'poweroff' not in local.events
    assert (prepared[2]['boot_directory'] / 'config.txt').read_bytes() == b'candidate firmware\n'


@pytest.mark.parametrize('status', ['failed', 'exited', 'timed_out'])
def test_failed_trial_recovers_without_display_callback(prepared, status):
    armed = arm(prepared)
    local = LocalTrial(armed, [status])
    result = boot(prepared, local)
    assert result.action == 'poweroff_requested'
    assert result.state.phase == 'restored'
    assert local.events[-2:] == ['quiesce', 'poweroff']
    assert all(p.stat().st_mode & 0o111 == 0 for p in prepared[5:])


def test_incomplete_activation_recovers_without_starting_trial(prepared):
    armed = arm(prepared)
    (prepared[0].directory / ('firmware-ready-' + armed.transition_id)).unlink()
    local = LocalTrial(armed)
    assert boot(prepared, local).state.phase == 'restored'
    assert 'start' not in local.events


def test_return_requires_explicit_verification(prepared):
    armed = arm(prepared)
    local = LocalTrial(armed, ['failed'])
    restored = boot(prepared, local).state
    returning = make(prepared, str(uuid.uuid4()), local)
    assert returning.boot(quiesce=local.quiesce, start_trial=local.start,
                         poll_trial=local.poll, poweroff=local.poweroff).action == 'return_verification_required'
    with pytest.raises(TransitionError):
        returning.finish_return(restored, physical_verified=False, quiesce=local.quiesce)
    result = returning.finish_return(restored, physical_verified=True, quiesce=local.quiesce)
    assert result.action == 'normal_ready' and result.state.confirmed == armed.confirmed
    assert all(p.stat().st_mode & 0o111 for p in prepared[5:])


def test_cancel_then_confirmed_boot(prepared):
    c = make(prepared)
    state = c.cancel(prepared[1])
    local = LocalTrial(state)
    assert boot(prepared, local).action == 'normal_ready'
    assert local.events == []
    with pytest.raises(TransitionError):
        c.cancel(prepared[1])


def test_failed_quiescence_prevents_arming(prepared):
    with pytest.raises(TransitionError):
        make(prepared).arm_and_poweroff(prepared[1], quiesce=lambda: False,
                                        show_swap=lambda: pytest.fail('display'),
                                        poweroff=lambda: pytest.fail('poweroff'))
    assert prepared[0].load() == prepared[1]


def test_failed_swap_presentation_does_not_poweroff(prepared):
    with pytest.raises(TransitionError):
        make(prepared).arm_and_poweroff(prepared[1], quiesce=lambda: True,
                                        show_swap=lambda: False,
                                        poweroff=lambda: pytest.fail('poweroff'))
    assert prepared[0].load().phase == 'armed'


def test_lock_contention(prepared):
    with monitor.coordinator_lock(prepared[0]), pytest.raises(TransitionError):
        make(prepared).cancel(prepared[1])
