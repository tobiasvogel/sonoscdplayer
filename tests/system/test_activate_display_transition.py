"""Install the existing display supervisor in a temporary filesystem only."""
from dataclasses import replace
import os
from pathlib import Path
import shutil
import stat
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from tools import display_service_gate as gates
from tools import display_transition_runtime as runtime
from tools import install_runtime_services as installer
from sonoscdplayer.hardware.displays.pins import load_display_pins
from sonoscdplayer.hardware.displays.transition import TransitionStore


ROOT = Path(__file__).resolve().parents[2]
HARDWARE = tuple(unit for unit in gates.UNITS if unit != 'sonoscdplayer-exitrd.service')
SUPERVISOR = b'[Unit]\nDescription=Test supervisor\n[Install]\nWantedBy=multi-user.target\n'


class Installation:
    def __init__(self, tmp_path):
        self.units = tmp_path / 'units'
        self.units.mkdir()
        self.hook = tmp_path / 'hooks/sonoscdplayer-final-screen'
        self.hook.parent.mkdir()
        shutil.copyfile(ROOT / 'systemd/sonoscdplayer-final-shutdown-hook', self.hook)
        self.hook.chmod(0o755)
        self.legacy = self.hook.read_bytes()
        self.player = tmp_path / 'player.toml'
        self.player.write_text('[display]\ncontroller = "ssd1327"\n')
        self.interface = tmp_path / 'interface.toml'
        self.interface.write_text('')
        self.store = TransitionStore(tmp_path / 'state')
        self.gate = gates.ServiceGate(directory=tmp_path / 'run')
        self.permit = self.gate.directory / gates.PERMIT
        self.supervisor = self.units / installer.TRANSITION
        self.link = self.units / 'multi-user.target.wants' / installer.TRANSITION
        self.calls = []

    def files(self):
        return installer.activation_plan(ROOT, self.units, self.hook, SUPERVISOR, HARDWARE)

    def state(self):
        return installer.activation_state(self.store, load_display_pins(self.player),
                                          self.units, self.files(), self.hook, ROOT)

    def run(self, args, **kwargs):
        assert kwargs == {'check': True}
        self.calls.append(args[1:])
        # The installer must hold the real runtime lock through all writes.
        with pytest.raises(ValueError, match='already running'):
            with runtime.runtime_lock(self.store):
                pytest.fail('activation released the runtime lock')
        assert self.store.load().phase == 'confirmed'
        assert self.permit.is_file()
        if args[1:] == ['--no-reload', 'enable', installer.TRANSITION]:
            assert self.supervisor.read_bytes() == SUPERVISOR
            self.link.parent.mkdir(exist_ok=True)
            if not self.link.exists():
                self.link.symlink_to(self.supervisor)
        elif args[1:] == ['daemon-reload']:
            assert all(target.read_bytes() == source.read_bytes() for source, target in self.files())
            assert self.hook.read_bytes() == runtime.HOOK_SOURCE.read_bytes()
        else:
            pytest.fail(f'Unexpected systemctl operation: {args}')
        return subprocess.CompletedProcess(args, 0)

    def apply(self, *, run=None, state=None):
        if state is None:
            state = self.state()
        installer.install_activation(ROOT, self.units, self.hook, SUPERVISOR, HARDWARE,
                                     self.store, self.player, runtime, self.gate,
                                     gates.PERMIT, load_display_pins, state,
                                     run=self.run if run is None else run)


@pytest.fixture
def f(tmp_path):
    return Installation(tmp_path)


def test_preview_has_no_writes_and_only_hardware_gates(f):
    assert f.state() is None
    assert {target.parent.name.removesuffix('.d') for _, target in f.files()} == set(HARDWARE)
    assert not list(f.units.iterdir())
    assert not f.store.directory.exists() and not f.gate.directory.exists()
    assert f.hook.read_bytes() == f.legacy


def test_initial_activation_and_repeat(f):
    original_config = f.player.read_bytes()
    f.apply()
    assert f.store.load().confirmed == load_display_pins(f.player)
    record = (f.store.directory / 'transition.json').read_bytes()
    assert f.link.resolve() == f.supervisor
    assert stat.S_IMODE(f.supervisor.stat().st_mode) == 0o644
    assert stat.S_IMODE(f.permit.stat().st_mode) == 0o600
    assert stat.S_IMODE(f.hook.stat().st_mode) == 0o755
    assert f.hook.read_bytes() == runtime.HOOK_SOURCE.read_bytes()
    assert f.player.read_bytes() == original_config
    assert f.calls == [['--no-reload', 'enable', installer.TRANSITION], ['daemon-reload']]
    f.apply()
    assert (f.store.directory / 'transition.json').read_bytes() == record
    assert f.calls == [['--no-reload', 'enable', installer.TRANSITION], ['daemon-reload']] * 2


def test_failed_enable_does_not_install_any_gate(f):
    def fail(args, **kwargs):
        assert args[1:] == ['--no-reload', 'enable', installer.TRANSITION]
        assert all(not target.exists() for _, target in f.files())
        raise subprocess.CalledProcessError(1, args)
    with pytest.raises(subprocess.CalledProcessError):
        f.apply(run=fail)
    assert f.store.load().phase == 'confirmed'
    assert f.hook.read_bytes() == f.legacy
    assert all(not target.exists() for _, target in f.files())
    f.apply()
    assert f.hook.read_bytes() == runtime.HOOK_SOURCE.read_bytes()


def test_enable_must_create_expected_boot_link(f):
    with pytest.raises(ValueError, match='expected boot link'):
        f.apply(run=lambda *a, **kw: subprocess.CompletedProcess(a, 0))
    assert all(not target.exists() for _, target in f.files())
    assert f.hook.read_bytes() == f.legacy


def test_interrupted_gate_install_can_resume(f, monkeypatch):
    actual_publish = installer.publish_file
    first, second = [target for _, target in f.files()][:2]
    def interrupted(path, content, mode):
        if path == second:
            raise OSError('synthetic interrupted write')
        actual_publish(path, content, mode)
    with monkeypatch.context() as m:
        m.setattr(installer, 'publish_file', interrupted)
        with pytest.raises(OSError, match='interrupted'):
            f.apply()
    assert f.link.is_symlink() and first.is_file() and not second.exists()
    assert f.store.load().phase == 'confirmed'
    assert f.hook.read_bytes() == f.legacy
    f.apply()
    assert all(target.is_file() for _, target in f.files())
    assert f.hook.read_bytes() == runtime.HOOK_SOURCE.read_bytes()


def test_failed_reload_can_resume(f):
    def fail(args, **kwargs):
        if args[1:] == ['daemon-reload']:
            raise subprocess.CalledProcessError(1, args)
        return f.run(args, **kwargs)
    with pytest.raises(subprocess.CalledProcessError):
        f.apply(run=fail)
    assert all(target.is_file() for _, target in f.files())
    assert f.hook.read_bytes() == runtime.HOOK_SOURCE.read_bytes()
    f.apply()
    assert f.calls[-1] == ['daemon-reload']


def test_empty_initial_state_with_only_locks_can_resume(f):
    f.store.directory.mkdir(mode=0o700)
    (f.store.directory / 'runtime.lock').touch(mode=0o600)
    assert f.state() is None
    assert not (f.store.directory / 'transition.lock').exists()
    f.apply()
    assert f.store.load().phase == 'confirmed'


def test_incomplete_state_with_artifacts_is_refused(f):
    f.store.directory.mkdir(mode=0o700)
    (f.store.directory / 'backup-unexpected').mkdir()
    with pytest.raises(ValueError, match='Incomplete display state'):
        f.state()
    assert not f.supervisor.exists()


@pytest.mark.parametrize('artifact', ['unit', 'gate', 'hook'])
def test_managed_artifacts_without_state_refused(f, artifact):
    if artifact == 'unit':
        f.supervisor.write_bytes(SUPERVISOR)
    elif artifact == 'gate':
        source, target = f.files()[0]
        target.parent.mkdir()
        target.write_bytes(source.read_bytes())
    else:
        f.hook.write_bytes(runtime.HOOK_SOURCE.read_bytes())
    with pytest.raises(ValueError, match='without state'):
        f.state()
    assert not f.store.directory.exists()


@pytest.mark.parametrize('phase', ['prepared', 'armed', 'pending_confirmation', 'rollback_required', 'restored'])
def test_open_transition_refused(f, phase):
    state = runtime.initialize_confirmed(f.store, f.player)
    boot = str(uuid.uuid4())
    state = f.store.prepare(state, replace(state.confirmed, controller='ssd1351'), boot_id=boot)
    if phase != 'prepared':
        state = f.store.arm(state, boot_id=boot)
        if phase != 'armed':
            boot = str(uuid.uuid4())
            state = f.store.observe_boot(state, boot_id=boot, now_ns=1, timeout_ns=100)
            if phase != 'pending_confirmation':
                state = f.store.request_rollback(state, boot_id=boot)
                if phase == 'restored':
                    state = f.store.mark_restored(state, boot_id=boot)
    assert state.phase == phase
    with pytest.raises(ValueError, match='confirmed'):
        f.state()
    assert not f.supervisor.exists() and not f.permit.exists()


def test_changed_player_configuration_refused_even_after_preview(f):
    initial = runtime.initialize_confirmed(f.store, f.player)
    assert f.state() == initial
    f.player.write_text('[display]\ncontroller = "ssd1351"\n')
    with pytest.raises(ValueError, match='changed during activation'):
        f.apply(state=initial)
    assert not f.calls and not f.supervisor.exists()
    assert f.store.load() == initial


def test_corrupt_state_refused_without_repair(f):
    runtime.initialize_confirmed(f.store, f.player)
    record = f.store.directory / 'transition.json'
    record.write_text('{}')
    with pytest.raises(ValueError, match='invalid display transition state'):
        f.state()
    assert record.read_text() == '{}'
    assert not f.supervisor.exists()


def test_runtime_lock_contention_refuses_install(f):
    initial = runtime.initialize_confirmed(f.store, f.player)
    with runtime.runtime_lock(f.store):
        with pytest.raises(ValueError, match='already running'):
            f.apply(state=initial)
    assert not f.supervisor.exists() and not f.permit.exists()


@pytest.mark.parametrize('problem', ['supervisor', 'gate', 'extra-dropin', 'hook', 'extra-hook', 'symlink', 'obsolete'])
def test_conflicting_installation_refused(f, problem):
    source, target = f.files()[0]
    if problem == 'supervisor':
        f.supervisor.write_text('local override')
    elif problem in ('gate', 'extra-dropin', 'symlink'):
        target.parent.mkdir()
        if problem == 'gate':
            target.write_text('local override')
        elif problem == 'extra-dropin':
            (target.parent / 'extra.conf').write_text('local override')
        else:
            target.symlink_to(source)
    elif problem == 'hook':
        f.hook.write_text('local override')
    elif problem == 'extra-hook':
        (f.hook.parent / 'sonoscdplayer-other').touch()
    else:
        old = f.units / (installer.TARGET + '.d/50-display-transition-gate.conf')
        old.parent.mkdir()
        old.write_bytes(installer._OBSOLETE_GATES[installer.TARGET])
    with pytest.raises(ValueError):
        f.files()
    assert not f.store.directory.exists() and not f.gate.directory.exists()


def test_ordinary_install_plan_accepts_exact_managed_gates(f, tmp_path):
    f.apply()
    rendered = tmp_path / 'rendered'
    rendered.mkdir()
    for unit in installer.UNITS[:4]:
        (rendered / unit).write_text('[Unit]\nDescription=Test\n')
    target = tmp_path / installer.TARGET
    target.write_text('[Unit]\nDescription=Test\n')
    files = installer.plan(rendered, f.units, tmp_path / 'polkit', target_unit=target)
    assert len(files) == 5
    source, destination = f.files()[0]
    destination.write_text('locally modified')
    with pytest.raises(ValueError, match='modified managed display gate'):
        installer.plan(rendered, f.units, tmp_path / 'polkit', target_unit=target)
    destination.unlink()
    with pytest.raises(ValueError, match='Missing or modified'):
        installer.plan(rendered, f.units, tmp_path / 'polkit', target_unit=target)
    destination.write_bytes(source.read_bytes())
    (destination.parent / 'extra.conf').touch()
    with pytest.raises(ValueError, match='drop-ins require review'):
        installer.plan(rendered, f.units, tmp_path / 'polkit', target_unit=target)


@pytest.mark.parametrize('problem', [None, 'user', 'cwd', 'interpreter', 'config', 'dropin', 'reload',
                                     'disabled-target', 'masked-required', 'exitrd'])
def test_inspect_existing_services_without_changes(f, problem):
    python = ROOT / '.venv/bin/python'
    commands = []
    def run(args, **kwargs):
        commands.append(args[1:])
        unit = args[-1]
        if args[1] == 'is-enabled':
            return SimpleNamespace(returncode=int(problem == 'disabled-target'),
                                   stdout='disabled\n' if problem == 'disabled-target' else 'enabled\n')
        assert args[1] == 'show'
        if '--property=User,WorkingDirectory,ExecStart' in args:
            user = 'other' if problem == 'user' else 'music'
            cwd = ROOT / ('wrong' if problem == 'cwd' else 'src')
            executable = '/usr/bin/python3' if unit == installer.UNITS[1] else str(python)
            if problem == 'interpreter':
                executable = '/wrong/python'
            flag = '--display-config' if unit == installer.UNITS[2] else '--config'
            config = f.interface if unit == installer.UNITS[3] else f.player
            if problem == 'config':
                config = f.player.with_name('wrong.toml')
            return SimpleNamespace(returncode=0, stdout=f'User={user}\nWorkingDirectory={cwd}\n'
                                   f'ExecStart={{ path={executable} ; argv[]={executable} -m example {flag} {config} ; }}\n')
        if unit in gates.OPTIONAL and not (problem == 'exitrd' and unit == 'sonoscdplayer-exitrd.service'):
            return SimpleNamespace(returncode=1, stdout='LoadState=not-found\nActiveState=inactive\nJob=0\n')
        load = 'masked' if problem == 'masked-required' else 'loaded'
        reload = 'yes' if problem == 'reload' else 'no'
        dropin = '/unexpected.conf' if problem == 'dropin' else ''
        return SimpleNamespace(returncode=0, stdout=f'LoadState={load}\nNeedDaemonReload={reload}\nDropInPaths={dropin}\n')
    gate = gates.ServiceGate(directory=f.gate.directory, run=run)
    args = (gate, gates, ROOT, f.units, python, 'music', f.player, f.interface)
    if problem is None:
        installer.check_installed_units(*args)
    else:
        with pytest.raises(ValueError):
            installer.check_installed_units(*args)
    assert commands and all(cmd[0] in ('show', 'is-enabled') for cmd in commands)
    assert not f.gate.directory.exists()


def test_unconfirmed_apply_refused_before_install():
    with pytest.raises(SystemExit) as error:
        installer.main(['--activate-display-transition', '--service-user', 'music',
                        '--venv', '/opt/player/.venv', '--apply'])
    assert error.value.code == 2


def test_setup_dispatches_activation_help():
    result = subprocess.run(['bash', str(ROOT / 'scripts/setup.sh'),
                             '--activate-display-transition', '--help'],
                            capture_output=True, text=True, check=True)
    assert '--confirm-working-display' in result.stdout
    assert '--service-user' in result.stdout


@pytest.mark.parametrize('mode,uid,accepted', [
    (stat.S_IFDIR | 0o755, 0, True),
    (stat.S_IFREG | 0o644, 0, True),
    (stat.S_IFREG | 0o664, 0, False),
    (stat.S_IFDIR | 0o777, 0, False),
    (stat.S_IFREG | 0o644, 1000, False),
    (stat.S_IFLNK | 0o777, 0, False),
])
def test_privileged_installation_path_policy(mode, uid, accepted):
    path = SimpleNamespace(lstat=lambda: SimpleNamespace(st_uid=uid, st_mode=mode))
    if accepted:
        installer.check_root_path(path)
    else:
        with pytest.raises(ValueError, match='Root-owned'):
            installer.check_root_path(path)
