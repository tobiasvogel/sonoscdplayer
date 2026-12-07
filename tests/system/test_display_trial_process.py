"""Process supervision tests; no GPIO, services or installed configuration."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import pwd
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock
import subprocess
import sys
import time

import pytest

from tools import display_trial_process as trial


@dataclass(frozen=True)
class Candidate:
    controller: str = 'ssd1351'
    adopt_boot_splash: bool = True


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(trial.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(trial.pwd, 'getpwnam', lambda name: SimpleNamespace(
        pw_name=name, pw_uid=1001, pw_gid=1002, pw_dir='/nonexistent'))
    monkeypatch.setattr(trial.os, 'getgrouplist', lambda name, gid: [gid, 1003])
    state = SimpleNamespace(phase='pending_confirmation', boot_id='boot',
                            transition_id='trial', deadline_ns=100, candidate=Candidate())
    store = Mock(directory=tmp_path)
    store.load.return_value = state
    clock = Mock(return_value=10)
    return trial.TrialProcess(store, boot_id='boot', player_config=tmp_path / 'player',
                              interface_config=tmp_path / 'interface', language='de',
                              clock=clock, python=sys.executable, service_user="test-account",
                              worker_script=Path(trial.__file__).absolute())


@pytest.mark.parametrize('code,status', [(None, 'pending'), (0, 'passed'),
    (10, 'failed'), (11, 'timed_out'), (1, 'exited'), (-9, 'exited')])
def test_poll_exit_status(adapter, monkeypatch, code, status):
    process = Mock()
    process.poll.return_value = code
    spawn = Mock(return_value=process)
    monkeypatch.setattr(trial.subprocess, 'Popen', spawn)
    assert adapter.start() is True
    args = spawn.call_args.args[0]
    assert '--state-dir' not in args
    assert str(adapter.store.directory) not in args
    assert json.loads(args[args.index('--candidate') + 1]) == {
        'controller': 'ssd1351', 'adopt_boot_splash': False}
    assert args[1:3] == ['-I', '-B']
    assert spawn.call_args.kwargs['user'] == 1001
    assert spawn.call_args.kwargs['group'] == 1002
    assert spawn.call_args.kwargs['extra_groups'] == [1002, 1003]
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


@pytest.mark.parametrize('field,value', [('service_user', None), ('python', None),
    ('worker_script', None), ('python', Path('python')), ('worker_script', Path('worker.py'))])
def test_explicit_launch_configuration_required(adapter, monkeypatch, field, value):
    setattr(adapter, field, value)
    spawn = Mock()
    monkeypatch.setattr(trial.subprocess, 'Popen', spawn)
    with pytest.raises(ValueError, match='explicit service user'):
        adapter.start()
    spawn.assert_not_called()


@pytest.mark.parametrize('uid,gid,groups', [(0, 1002, [1002]), (1001, 0, [0]),
                                           (1001, 1002, [1002, 0])])
def test_root_credentials_rejected(adapter, monkeypatch, uid, gid, groups):
    monkeypatch.setattr(trial.pwd, 'getpwnam', lambda name: SimpleNamespace(
        pw_name=name, pw_uid=uid, pw_gid=gid, pw_dir='/nonexistent'))
    monkeypatch.setattr(trial.os, 'getgrouplist', lambda name, gid: groups)
    spawn = Mock()
    monkeypatch.setattr(trial.subprocess, 'Popen', spawn)
    with pytest.raises(ValueError, match='root'):
        adapter.start()
    spawn.assert_not_called()


def test_unprivileged_supervisor_cannot_switch_accounts(adapter, monkeypatch):
    monkeypatch.setattr(trial.os, 'geteuid', lambda: 1004)
    with pytest.raises(PermissionError):
        adapter.start()


def test_worker_rejects_root_before_importing_hardware(monkeypatch):
    monkeypatch.setattr(trial.os, 'geteuid', lambda: 0)
    with pytest.raises(PermissionError, match='must not run as root'):
        trial.worker(SimpleNamespace())


def test_real_worker_launch_drops_credentials():
    if os.geteuid() != 0:
        pytest.skip('requires a root test runner, never uses sudo')
    try:
        account = pwd.getpwnam('nobody')
    except KeyError:
        pytest.skip('no non-root test account')
    groups = os.getgrouplist(account.pw_name, account.pw_gid)
    if account.pw_uid == 0 or account.pw_gid == 0 or 0 in groups:
        pytest.skip('test account has root credentials')
    with tempfile.TemporaryDirectory(prefix='display-trial-test-') as tmp:
        root = Path(tmp)
        root.chmod(0o755)
        tools = root / 'tools'
        tools.mkdir(mode=0o755)
        private = root / 'private'
        private.mkdir(mode=0o700)
        (private / 'state.json').write_text('{}')
        script = tools / 'worker.py'
        script.write_text('import os, sys\n'
                          f'assert os.getuid() == os.geteuid() == {account.pw_uid}\n'
                          f'assert os.getgid() == os.getegid() == {account.pw_gid}\n'
                          f'assert sorted(os.getgroups()) == {sorted(groups)!r}\n'
                          'assert "--state-dir" not in sys.argv\n'
                          'assert "PYTHONPATH" not in os.environ\n'
                          f'assert not os.access({str(private / "state.json")!r}, os.R_OK)\n')
        script.chmod(0o644)
        state = SimpleNamespace(phase='pending_confirmation', boot_id='boot',
                                deadline_ns=100, candidate=Candidate())
        store = Mock()
        store.load.return_value = state
        process = trial.TrialProcess(store, boot_id='boot', player_config=root / 'player',
                                     interface_config=root / 'interface', language='de',
                                     clock=lambda: 10, python=sys.executable,
                                     service_user=account.pw_name, worker_script=script)
        try:
            assert process.start()
            assert process.process.wait(timeout=5) == 0
            assert process.poll() == 'passed'
        finally:
            process.stop()


@pytest.mark.parametrize('scenario', ['passed', 'wrong_boot', 'expired', 'wrong_config', 'late',
                                        'saved_language', 'language_timeout'])
def test_worker_checks_candidate_and_deadline(monkeypatch, scenario):
    # Exercise the worker's real validation, replacing only hardware imports.
    monkeypatch.setattr(trial.os, 'geteuid', lambda: 1001)
    monkeypatch.setattr(trial, '_bind_parent', Mock())
    monkeypatch.setattr(trial.sys, 'path', list(trial.sys.path))
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    clock = Mock(side_effect=[100 if scenario == 'expired' else 10,
                              100 if scenario == 'language_timeout' else 15,
                              100 if scenario == 'late' else 20])
    resolve_language = Mock(return_value='en')
    monkeypatch.setattr(trial, 'trial_language', resolve_language)
    monkeypatch.setattr(trial, 'boottime_ns', clock)
    display = Candidate(controller='ssd1327' if scenario == 'wrong_config' else 'ssd1351',
                        adopt_boot_splash=False)
    load_pins = Mock(return_value=display)
    load_interface = Mock(return_value=object())
    run = Mock(return_value='passed')
    modules = {
        'sonoscdplayer.hardware.displays.pins': SimpleNamespace(
            DisplayPins=Candidate, load_display_pins=load_pins),
        'sonoscdplayer.hardware.inputs.event_engine': SimpleNamespace(load_config=load_interface),
        'sonoscdplayer.ui.display_trial': SimpleNamespace(run_trial=run),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    args = SimpleNamespace(parent_pid=2, boot_id='wrong' if scenario == 'wrong_boot' else boot,
                           deadline_ns=100, player_config='player', interface_config='interface',
                           language=None if scenario in ('saved_language', 'language_timeout') else 'de',
                           candidate=json.dumps({'controller': 'ssd1351',
                                                               'adopt_boot_splash': False}))
    if scenario in ('wrong_boot', 'wrong_config'):
        with pytest.raises(RuntimeError):
            trial.worker(args)
        run.assert_not_called()
    else:
        assert trial.worker(args) == (0 if scenario in ('passed', 'saved_language') else 11)
        if scenario in ('expired', 'language_timeout'):
            run.assert_not_called()
        else:
            run.assert_called_once_with(display, load_interface.return_value,
                                        deadline_ns=100, language='en' if scenario == 'saved_language' else 'de')
    if scenario in ('saved_language', 'language_timeout'):
        resolve_language.assert_called_once_with('player')
    else:
        resolve_language.assert_not_called()


def test_default_launch_leaves_language_to_worker(adapter, monkeypatch):
    adapter.language = None
    spawn = Mock()
    monkeypatch.setattr(trial.subprocess, 'Popen', spawn)
    assert adapter.start()
    assert '--language' not in spawn.call_args.args[0]
    assert 'STATE_DIRECTORY' not in spawn.call_args.kwargs['env']


@pytest.mark.parametrize('saved,configured,expected', [
    ('en', 'de', 'en'), (None, 'de', 'de'), (None, 'en', 'en'),
    (None, ValueError('invalid UI TOML'), 'en'),
    (None, OSError('unreadable UI TOML'), 'en'),
])
def test_worker_language_uses_existing_ui_preference(monkeypatch, tmp_path,
                                                    saved, configured, expected):
    languages = ('de', 'en')
    state = Mock()
    state.language.return_value = saved
    load_ui_config = Mock()
    if isinstance(configured, Exception):
        load_ui_config.side_effect = configured
    else:
        load_ui_config.return_value = SimpleNamespace(language=configured)
    modules = {
        'sonoscdplayer.ui.config': SimpleNamespace(load_ui_config=load_ui_config),
        'sonoscdplayer.ui.i18n': SimpleNamespace(available_languages=lambda: languages),
        'sonoscdplayer.ui.language_state': SimpleNamespace(UiState=Mock(return_value=state)),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    assert trial.trial_language(tmp_path / 'player.toml') == expected
    state.language.assert_called_once_with(languages)
    if saved is None:
        load_ui_config.assert_called_once_with(tmp_path / 'ui.toml')
    else:
        load_ui_config.assert_not_called()
