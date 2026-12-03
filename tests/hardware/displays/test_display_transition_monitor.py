"""Independent supervision with real state and recovery, fake local process I/O."""
from pathlib import Path
import uuid

import pytest

from test_display_transition_activation import prepared, arm  # noqa: F401
from tools import activate_display_transition as activation
from tools import monitor_display_transition as monitor
from tools import rollback_display_transition as recovery
from sonoscdplayer.hardware.displays.pins import load_display_pins
from sonoscdplayer.hardware.displays.transition import TransitionError


class LocalTrial:
    def __init__(self, state, results=('pending',)):
        self.now = 100
        self.state = state
        self.events = []
        self.results = iter(results)
        self.last_result = 'pending'
        self.quiesced = True
        self.poweroff_accepted = True

    def clock(self):
        return self.now

    def sleep(self, seconds):
        assert 0 < seconds <= monitor.POLL_NS / 1_000_000_000
        self.now += round(seconds * 1_000_000_000)
        self.events.append('sleep')

    def start(self):
        self.events.append('start')
        return True

    def poll(self):
        self.events.append('poll')
        self.last_result = next(self.results, self.last_result)
        return self.last_result

    def quiesce(self):
        self.events.append('quiesce')
        return self.quiesced

    def poweroff(self):
        self.events.append('poweroff')
        return self.poweroff_accepted


def activate(prepared, *, timeout=monitor.TRIAL_TIMEOUT_NS):
    store, _, paths, *_ = prepared
    return activation.activate_trial(store, arm(prepared), boot_id=str(uuid.uuid4()),
                                     now_ns=100, timeout_ns=timeout, **paths)


def run(prepared, state, local, **overrides):
    store, _, paths, *_ = prepared
    args = dict(boot_id=state.boot_id, **paths, start_trial=local.start,
                poll_trial=local.poll, quiesce=local.quiesce, poweroff=local.poweroff,
                clock=local.clock, sleep=local.sleep)
    return monitor.monitor_trial(store, state, **(args | overrides))


def assert_restored(prepared, result, local):
    store, original, paths, _, _, renderer, hook, script = prepared
    assert result.action == 'poweroff_requested'
    assert result.state.phase == 'restored' and store.load() == result.state
    assert local.events[-2:] == ['quiesce', 'poweroff']
    assert load_display_pins(paths['player_config']) == original.confirmed
    assert b'splash_screen=' not in (paths['boot_directory'] / 'config.txt').read_bytes()
    assert all(p.stat().st_mode & 0o111 == 0 for p in (renderer, hook, script))


@pytest.mark.parametrize('status,reason', [('failed', 'failed'), ('exited', 'exited'),
    ('timed_out', 'timed_out'), ('nonsense', 'invalid_result'), (None, 'invalid_result'),
    ('passed', 'finalizer_unavailable')])
def test_trial_failure_or_unavailable_finalizer_rolls_back(prepared, status, reason):
    state = activate(prepared)
    local = LocalTrial(state, [status])
    result = run(prepared, state, local)
    assert_restored(prepared, result, local)
    assert result.reason == reason
    assert local.events == ['start', 'poll', 'quiesce', 'poweroff']


def test_no_input_expires_at_original_deadline(prepared):
    state = activate(prepared, timeout=250_000_000)
    local = LocalTrial(state)
    result = run(prepared, state, local)
    assert_restored(prepared, result, local)
    assert result.reason == 'timed_out'
    assert local.now == state.deadline_ns
    assert local.events.count('sleep') == 3


def test_already_expired_does_not_start_ui(prepared):
    state = activate(prepared)
    local = LocalTrial(state)
    local.now = state.deadline_ns
    assert_restored(prepared, run(prepared, state, local), local)
    assert local.events == ['quiesce', 'poweroff']


def test_late_pass_during_poll_loses_to_deadline(prepared):
    state = activate(prepared)
    local = LocalTrial(state)

    def poll():
        local.now = state.deadline_ns
        return 'passed'

    def commit(*args, **kwargs):
        pytest.fail('late result was committed')

    result = run(prepared, state, local, poll_trial=poll, commit_candidate=commit)
    assert_restored(prepared, result, local)
    assert result.reason == 'timed_out'


def test_deadline_rechecked_after_quiescence(prepared):
    state = activate(prepared)
    local = LocalTrial(state, ['passed'])

    def stop():
        local.now = state.deadline_ns
        return local.quiesce()

    def commit(*args, **kwargs):
        pytest.fail('late result was committed')

    result = run(prepared, state, local, quiesce=stop, commit_candidate=commit)
    assert_restored(prepared, result, local)
    assert result.reason == 'timed_out'


def test_future_finalizer_runs_under_lock_and_owns_commit(prepared):
    store = prepared[0]
    state = activate(prepared)
    local = LocalTrial(state, ['pending', 'passed'])

    def finalizer(expected, *, boot_id, clock, **paths):
        # Test double only: the real finalizer must publish and verify assets.
        assert expected == state and boot_id == state.boot_id and paths == prepared[2]
        assert local.events[-1] == 'quiesce'
        with pytest.raises(TransitionError, match='already running'):
            with monitor.coordinator_lock(store):
                pytest.fail('second coordinator acquired lock')
        store.confirm(expected, boot_id=boot_id, now_ns=clock())
        local.events.append('commit')

    result = run(prepared, state, local, commit_candidate=finalizer)
    assert result.action == 'confirmed' and store.load() == result.state
    assert result.state.confirmed == state.candidate
    assert local.events == ['start', 'poll', 'sleep', 'poll', 'quiesce', 'commit']


@pytest.mark.parametrize('raises', [False, True])
def test_finalizer_without_commit_rolls_back(prepared, raises):
    state = activate(prepared)
    local = LocalTrial(state, ['passed'])

    def finalizer(*args, **kwargs):
        if raises:
            raise OSError('synthetic commit failure')

    result = run(prepared, state, local, commit_candidate=finalizer)
    assert_restored(prepared, result, local)
    assert result.reason == 'trial_error'


def test_error_after_state_change_never_guesses_rollback(prepared):
    store = prepared[0]
    state = activate(prepared)
    local = LocalTrial(state, ['passed'])

    def finalizer(expected, *, boot_id, clock, **paths):
        store.confirm(expected, boot_id=boot_id, now_ns=clock())
        raise OSError('synthetic error after state replacement')

    with pytest.raises(OSError, match='after state replacement'):
        run(prepared, state, local, commit_candidate=finalizer)
    assert store.load().phase == 'confirmed'
    assert local.events[-1] == 'quiesce' and 'poweroff' not in local.events


@pytest.mark.parametrize('where', ['start', 'poll'])
def test_adapter_exception_rolls_back(prepared, where):
    state = activate(prepared)
    local = LocalTrial(state)

    def broken():
        raise OSError('synthetic adapter failure')

    result = run(prepared, state, local, **{where + '_trial': broken})
    assert_restored(prepared, result, local)
    assert result.reason == 'trial_error'


def test_start_failure_rolls_back(prepared):
    state = activate(prepared)
    local = LocalTrial(state)
    result = run(prepared, state, local, start_trial=lambda: False)
    assert_restored(prepared, result, local)
    assert result.reason == 'start_failed'


def test_monitor_restart_does_not_retry_trial(prepared):
    state = activate(prepared)
    local = LocalTrial(state)

    class SimulatedDeath(BaseException):
        pass

    def die():
        raise SimulatedDeath()

    with pytest.raises(SimulatedDeath):
        run(prepared, state, local, poll_trial=die)
    assert prepared[0].load() == state
    claim = prepared[0].directory / ('monitor-started-' + state.transition_id)
    assert claim.read_text().strip() == state.boot_id
    assert claim.stat().st_mode & 0o777 == 0o600
    local.events.clear()
    result = run(prepared, state, local)
    assert_restored(prepared, result, local)
    assert result.reason == 'interrupted_monitor'
    assert local.events == ['quiesce', 'poweroff']


def test_corrupt_claim_still_prevents_second_trial(prepared):
    state = activate(prepared)
    local = LocalTrial(state)
    (prepared[0].directory / ('monitor-started-' + state.transition_id)).write_text('')
    result = run(prepared, state, local)
    assert_restored(prepared, result, local)
    assert result.reason == 'interrupted_monitor'


def test_new_boot_during_trial_rolls_back_without_start(prepared):
    state = activate(prepared)
    local = LocalTrial(state)
    boot = str(uuid.uuid4())
    result = run(prepared, state, local, boot_id=boot)
    assert_restored(prepared, result, local)
    assert result.reason == 'interrupted_boot' and result.state.boot_id == boot
    assert 'start' not in local.events


def test_incomplete_activation_in_new_boot_rolls_back(prepared):
    state = arm(prepared)
    local = LocalTrial(state)
    result = run(prepared, state, local, boot_id=str(uuid.uuid4()))
    assert_restored(prepared, result, local)
    assert result.reason == 'incomplete_activation'
    assert 'start' not in local.events


def test_missing_ready_marker_rolls_back_without_start(prepared):
    state = activate(prepared)
    local = LocalTrial(state)
    (prepared[0].directory / ('trial-ready-' + state.transition_id)).unlink()
    result = run(prepared, state, local)
    assert_restored(prepared, result, local)
    assert 'start' not in local.events


def test_quiescence_failure_blocks_writes_and_poweroff(prepared):
    state = activate(prepared)
    local = LocalTrial(state, ['failed'])
    local.quiesced = False
    player = prepared[2]['player_config']
    before = player.read_bytes()
    with pytest.raises(TransitionError, match='quiesced'):
        run(prepared, state, local)
    assert prepared[0].load().phase == 'rollback_required'
    assert player.read_bytes() == before and 'poweroff' not in local.events
    local.quiesced = True
    result = run(prepared, prepared[0].load(), local)
    assert_restored(prepared, result, local)
    assert result.reason == 'resume_rollback'
    assert local.events.count('start') == 1


def test_restore_error_stays_gated_and_can_resume(prepared, monkeypatch):
    state = activate(prepared)
    local = LocalTrial(state, ['failed'])
    original = recovery.restore_for_shutdown

    def broken(*args, **kwargs):
        raise OSError('synthetic restore failure')

    monkeypatch.setattr(recovery, 'restore_for_shutdown', broken)
    with pytest.raises(OSError, match='restore failure'):
        run(prepared, state, local)
    assert prepared[0].load().phase == 'rollback_required'
    assert 'poweroff' not in local.events
    monkeypatch.setattr(recovery, 'restore_for_shutdown', original)
    assert_restored(prepared, run(prepared, prepared[0].load(), local), local)
    assert local.events.count('start') == 1


def test_failed_poweroff_can_retry_without_new_trial(prepared):
    state = activate(prepared)
    local = LocalTrial(state, ['failed'])
    local.poweroff_accepted = False
    with pytest.raises(TransitionError, match='poweroff'):
        run(prepared, state, local)
    restored = prepared[0].load()
    assert restored.phase == 'restored'
    local.poweroff_accepted = True
    assert_restored(prepared, run(prepared, restored, local), local)
    assert local.events.count('start') == 1


def test_restored_new_boot_requires_physical_return_verification(prepared):
    state = activate(prepared)
    local = LocalTrial(state, ['failed'])
    restored = run(prepared, state, local).state
    local.events.clear()
    result = run(prepared, restored, local, boot_id=str(uuid.uuid4()))
    assert result.action == 'return_verification_required'
    assert result.state == restored == prepared[0].load()
    assert not local.events


@pytest.mark.parametrize('phase', ['prepared', 'armed'])
def test_monitor_refuses_pretrial_in_same_boot(prepared, phase):
    state = prepared[1] if phase == 'prepared' else arm(prepared)
    local = LocalTrial(state)
    with pytest.raises(TransitionError, match='activated trial'):
        run(prepared, state, local)
    assert not local.events and prepared[0].load() == state


def test_stale_state_refused(prepared):
    state = activate(prepared)
    local = LocalTrial(state)
    with pytest.raises(TransitionError, match='stale'):
        run(prepared, prepared[1], local)
    assert not local.events and prepared[0].load() == state


def test_second_coordinator_refused(prepared):
    state = activate(prepared)
    local = LocalTrial(state)
    with monitor.coordinator_lock(prepared[0]):
        with pytest.raises(TransitionError, match='already running'):
            run(prepared, state, local)
    assert not local.events and prepared[0].load() == state


def test_unsafe_coordinator_lock_refused(prepared):
    state = activate(prepared)
    local = LocalTrial(state)
    lock = prepared[0].directory / 'coordinator.lock'
    lock.symlink_to(Path('transition.lock'))
    with pytest.raises(OSError):
        run(prepared, state, local)
    assert not local.events and prepared[0].load() == state
