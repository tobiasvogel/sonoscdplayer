"""Process supervision tests; no GPIO, services or installed configuration."""
from types import SimpleNamespace
from unittest.mock import Mock
import subprocess
import sys
import time

import pytest

from tools import display_trial_process as trial


@pytest.fixture
def adapter(tmp_path):
    state = SimpleNamespace(phase='pending_confirmation', boot_id='boot',
                            transition_id='trial', deadline_ns=100)
    store = Mock(directory=tmp_path)
    store.load.return_value = state
    clock = Mock(return_value=10)
    return trial.TrialProcess(store, boot_id='boot', player_config=tmp_path / 'player',
                              interface_config=tmp_path / 'interface', language='de',
                              clock=clock)


@pytest.mark.parametrize('code,status', [(None, 'pending'), (0, 'passed'),
    (10, 'failed'), (11, 'timed_out'), (1, 'exited'), (-9, 'exited')])
def test_poll_exit_status(adapter, monkeypatch, code, status):
    process = Mock()
    process.poll.return_value = code
    spawn = Mock(return_value=process)
    monkeypatch.setattr(trial.subprocess, 'Popen', spawn)
    assert adapter.start() is True
    args = spawn.call_args.args[0]
    assert args[args.index('--transition-id') + 1] == 'trial'
    assert args[args.index('--boot-id') + 1] == 'boot'
    assert args[args.index('--deadline-ns') + 1] == '100'
    assert adapter.poll() == status
    assert adapter.start() is False
    assert spawn.call_count == 1


@pytest.mark.parametrize('changed', ['phase', 'boot_id', 'deadline_ns'])
def test_stale_start(adapter, monkeypatch, changed):
    spawn = Mock()
    monkeypatch.setattr(trial.subprocess, 'Popen', spawn)
    setattr(adapter.store.load.return_value, changed,
            {'phase': 'restored', 'boot_id': 'other', 'deadline_ns': 10}[changed])
    assert adapter.start() is False
    spawn.assert_not_called()


def test_late_success_rejected(adapter, monkeypatch):
    monkeypatch.setattr(trial.subprocess, 'Popen', Mock(return_value=Mock(poll=Mock(return_value=0))))
    assert adapter.start()
    adapter.clock.return_value = 100
    assert adapter.poll() == 'timed_out'


def test_changed_state_rejected(adapter, monkeypatch):
    monkeypatch.setattr(trial.subprocess, 'Popen', Mock(return_value=Mock(poll=Mock(return_value=0))))
    assert adapter.start()
    adapter.store.load.return_value = None
    assert adapter.poll() == 'exited'


def test_initial_quiescence_allows_single_start(adapter, monkeypatch):
    spawn = Mock(return_value=Mock(poll=Mock(return_value=0)))
    monkeypatch.setattr(trial.subprocess, 'Popen', spawn)
    assert adapter.stop()
    assert adapter.start()
    assert adapter.stop()
    assert not adapter.start()


def test_unreapable_child_not_quiesced(adapter):
    process = Mock()
    process.poll.return_value = None
    process.wait.side_effect = subprocess.TimeoutExpired('worker', 1)
    adapter.process = process
    assert adapter.stop() is False
    process.terminate.assert_called_once()
    process.kill.assert_called_once()
    assert adapter.poll() == 'exited'


def test_real_blocked_child_terminated(adapter):
    # Ignore TERM to exercise actual KILL and reap, without touching GPIO.
    process = subprocess.Popen([sys.executable, '-u', '-c',
        'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); '
        'print("ready",flush=True); time.sleep(60)'], stdout=subprocess.PIPE)
    try:
        assert process.stdout.readline() == b'ready\n'
        adapter.process = process
        start = time.monotonic()
        assert adapter.stop()
        assert process.returncode == -9
        assert time.monotonic() - start < 3
        assert adapter.stop()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=2)
        process.stdout.close()


def test_wrong_parent_rejected():
    with pytest.raises(RuntimeError, match='supervisor'):
        trial._bind_parent(1)
