"""Recovery return verification: real state/locks, simulated systemd and display."""
from dataclasses import asdict
import json
from pathlib import Path
import signal
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import display_transition_runtime as runtime
from tools import display_trial_process as trial_process
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import (
    TransitionError, TransitionStore, TransitionState,
)


@pytest.fixture
def restored(tmp_path):
    directory = tmp_path / 'state'
    directory.mkdir(mode=0o700)
    store = TransitionStore(directory)
    old = DisplayPins(adopt_boot_splash=True)
    state = store.initialize(old)
    boot = str(uuid.uuid4())
    prepared = store.prepare(state, DisplayPins(controller='ssd1351'), boot_id=boot)
    armed = store.arm(prepared, boot_id=boot)
    pending = store.request_rollback(armed, boot_id=boot)
    return store, store.mark_restored(pending, boot_id=boot), str(uuid.uuid4())


@pytest.fixture
def adapter(restored, tmp_path, monkeypatch):
    store, state, boot = restored
    clock = Mock(return_value=10)
    coordinator = Mock(store=store, boot_id=boot,
                       paths={'system_root': tmp_path}, clock=clock)

    def check(expected):
        if store.load() != expected:
            raise TransitionError('stale coordinator state')

    def finish(expected, *, physical_verified, quiesce):
        assert physical_verified is True
        assert quiesce() is True
        return SimpleNamespace(action='normal_ready', state=store.finish_restore(expected, boot_id=boot))

    def sleep(seconds):
        clock.return_value += round(seconds * 1_000_000_000)

    coordinator._check.side_effect = check
    coordinator.finish_return.side_effect = finish
    coordinator.sleep.side_effect = sleep
    worker = Mock(start_return=Mock(return_value=True), poll=Mock(return_value='passed'),
                  stop=Mock(return_value=True))
    gate = Mock()
    controller = runtime.RuntimeCoordinator(coordinator, gate, worker)
    monkeypatch.setattr(controller, '_verify_shutdown_environment', Mock())
    monkeypatch.setattr(controller, 'quiesce', Mock(return_value=True))
    monkeypatch.setattr(controller, '_release', Mock())
    plan = Mock(return_value=({}, {'firmware': (tmp_path, b'old', 'expected', 'expected')}))
    monkeypatch.setattr(runtime.recovery, '_plan', plan)
    sync = Mock()
    monkeypatch.setattr(runtime.os, 'sync', sync)
    monkeypatch.setattr(runtime.monitor, 'TRIAL_TIMEOUT_NS', 3_000_000_000)
    return SimpleNamespace(runtime=controller, state=state, store=store, clock=clock,
                           worker=worker, gate=gate, coordinator=coordinator, plan=plan, sync=sync)


def test_success_reaps_worker_before_releasing(adapter):
    case = adapter
    events = []
    def start(state, deadline):
        assert state == case.state
        assert deadline == 3_000_000_010
        assert case.store.load() == state
        with pytest.raises(TransitionError, match='already running'):
            with runtime.runtime_lock(case.store):
                pytest.fail('return test did not hold runtime lock')
        events.append('start')
        return True
    def stop():
        events.append('stop')
        return True
    def release(result):
        assert case.store.load() == TransitionState('confirmed', case.state.confirmed)
        events.append('release')
    case.worker.start_return.side_effect = start
    case.worker.stop.side_effect = stop
    case.runtime._release.side_effect = release
    assert case.runtime.verify_return(case.state)
    assert events == ['start', 'stop', 'release']
    case.plan.assert_called_once_with(case.store, case.state, neutral=True,
                                      **case.coordinator.paths)
    case.gate.close.assert_called_once()


@pytest.mark.parametrize('status', ['failed', 'timed_out', 'exited', 'invalid'])
def test_failed_return_stays_restored(adapter, status):
    case = adapter
    case.worker.poll.return_value = status
    assert case.runtime.verify_return(case.state) is False
    assert case.store.load() == case.state
    case.worker.stop.assert_called_once()
    case.coordinator.finish_return.assert_not_called()
    case.runtime._release.assert_not_called()


def test_expired_test_keeps_sync_running(adapter):
    case = adapter
    case.worker.poll.return_value = 'pending'
    assert case.runtime.verify_return(case.state) is False
    assert case.store.load() == case.state
    assert case.sync.call_count >= 2
    case.runtime._release.assert_not_called()


def test_late_success_is_rejected(adapter):
    case = adapter
    def late():
        case.clock.return_value += 3_000_000_000
        return 'passed'
    case.worker.poll.side_effect = late
    assert case.runtime.verify_return(case.state) is False
    case.runtime._release.assert_not_called()


def test_failed_start_still_reaps(adapter):
    adapter.worker.start_return.return_value = False
    assert adapter.runtime.verify_return(adapter.state) is False
    adapter.worker.stop.assert_called_once()
    adapter.runtime._release.assert_not_called()


def test_unreapable_worker_never_releases(adapter):
    adapter.worker.stop.return_value = False
    with pytest.raises(TransitionError, match='reap'):
        adapter.runtime.verify_return(adapter.state)
    assert adapter.store.load() == adapter.state
    adapter.coordinator.finish_return.assert_not_called()
    adapter.runtime._release.assert_not_called()


@pytest.mark.parametrize('fault', ['same_boot', 'stale', 'changed_artifacts', 'quiesce'])
def test_return_prerequisites(adapter, fault):
    case = adapter
    state = case.state
    if fault == 'same_boot':
        case.coordinator.boot_id = state.boot_id
    elif fault == 'stale':
        state = None
    elif fault == 'changed_artifacts':
        case.plan.return_value = ({}, {'firmware': (Path('/unused'), b'old', 'expected', 'different')})
    else:
        case.runtime.quiesce.return_value = False
    with pytest.raises(TransitionError):
        case.runtime.verify_return(state)
    case.worker.start_return.assert_not_called()
    case.runtime._release.assert_not_called()
    assert case.store.load() == case.state


def test_exception_from_worker_reaps_without_release(adapter):
    adapter.worker.poll.side_effect = OSError('test failure')
    with pytest.raises(OSError):
        adapter.runtime.verify_return(adapter.state)
    adapter.worker.stop.assert_called_once()
    assert adapter.store.load() == adapter.state
    adapter.runtime._release.assert_not_called()


def test_request_is_explicit_and_coalesced(restored):
    store, state, boot = restored
    gate = Mock()
    gate._systemctl.return_value.returncode = 0
    runtime.request_return(store, boot, gate)
    gate._systemctl.assert_called_once_with('kill', '--kill-who=main', '--signal=SIGUSR1', runtime.SUPERVISOR)
    requests = runtime.ReturnRequest()
    adapter = Mock()
    result = SimpleNamespace(state=state)
    requests.receive(signal.SIGUSR1, None)
    requests.serve(adapter, result)
    adapter.verify_return.assert_not_called()
    requests.accepting = True
    requests.receive(signal.SIGUSR1, None)
    requests.receive(signal.SIGUSR1, None)
    def verify(expected):
        assert expected == state
        requests.receive(signal.SIGUSR1, None)  # ignore requests while busy
        return False
    adapter.verify_return.side_effect = verify
    requests.serve(adapter, result)
    requests.serve(adapter, result)
    adapter.verify_return.assert_called_once_with(state)
    requests.receive(signal.SIGUSR1, None)
    requests.serve(adapter, result)
    assert adapter.verify_return.call_count == 2


def test_same_boot_request_refused(restored):
    store, state, _ = restored
    gate = Mock()
    with pytest.raises(TransitionError, match='boot'):
        runtime.request_return(store, state.boot_id, gate)
    gate._systemctl.assert_not_called()


def test_signal_failure_reported(restored):
    store, _, boot = restored
    gate = Mock()
    gate._systemctl.return_value.returncode = 1
    with pytest.raises(TransitionError, match='request'):
        runtime.request_return(store, boot, gate)


@pytest.mark.parametrize('action', ['headless_recovery', 'return_verification_required'])
def test_recovery_loop_dispatches_only_in_later_boot(restored, action):
    store, state, boot = restored
    events = []
    def wait():
        events.append('request')
        store.finish_restore(state, boot_id=boot)
    def sleep(seconds):
        events.append(seconds)
        store.finish_restore(state, boot_id=boot)
    runtime.sync_during_recovery(store, SimpleNamespace(action=action, state=state),
                                 sync=lambda: events.append('sync'), sleep=sleep, on_wait=wait)
    assert events == ['sync', 'request' if action == 'return_verification_required' else 2]


def test_worker_return_uses_original_display_and_new_deadline(restored, tmp_path, monkeypatch):
    store, state, boot = restored
    process = Mock(poll=Mock(return_value=0))
    spawn = Mock(return_value=process)
    monkeypatch.setattr(trial_process.subprocess, 'Popen', spawn)
    adapter = trial_process.TrialProcess(store, boot_id=boot, player_config=tmp_path / 'player.toml',
                                         interface_config=tmp_path / 'interface.toml', clock=lambda: 10,
                                         python=Path('/usr/bin/python3'), worker_script=Path('/unused/worker.py'))
    monkeypatch.setattr(adapter, '_launch_options', Mock(return_value={}))
    assert adapter.start() is False  # never retry the rejected candidate
    assert adapter.start_return(state, 100)
    args = spawn.call_args.args[0]
    assert json.loads(args[args.index('--candidate') + 1]) == asdict(state.confirmed) | {'adopt_boot_splash': False}
    assert args[args.index('--boot-id') + 1] == boot
    assert args[args.index('--deadline-ns') + 1] == '100'
    assert adapter.poll() == 'passed'
    assert adapter.stop()
    assert adapter.start_return(state, 200)  # only after an explicit new request
    assert spawn.call_count == 2
    assert adapter.deadline_ns == 200
    process.poll.return_value = None
    assert adapter.start_return(state, 300) is False


@pytest.mark.parametrize('fault', ['same_boot', 'expired', 'stale'])
def test_return_worker_rejects_invalid_start(restored, tmp_path, monkeypatch, fault):
    store, state, boot = restored
    adapter = trial_process.TrialProcess(store, boot_id=state.boot_id if fault == 'same_boot' else boot,
                                         player_config=tmp_path / 'player', interface_config=tmp_path / 'interface',
                                         clock=lambda: 10)
    spawn = Mock()
    monkeypatch.setattr(trial_process.subprocess, 'Popen', spawn)
    assert adapter.start_return(None if fault == 'stale' else state, 10 if fault == 'expired' else 100) is False
    spawn.assert_not_called()
