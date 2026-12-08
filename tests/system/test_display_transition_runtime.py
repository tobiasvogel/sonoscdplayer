"""Exercise real state/coordinator/rollback with offline system and worker adapters."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import shutil
import subprocess
import uuid

import pytest

from tools import boot_config, display_service_gate as gate
from tools import display_transition_runtime as runtime
from tools.coordinate_display_transition import DisplayCoordinator, BootResult
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore


class Trial:
    def __init__(self, fixture, status):
        self.fixture, self.status = fixture, status
        self.started = False
        self.stop_ok = True

    def start(self):
        assert not self.fixture.permit.exists()
        assert self.fixture.store.load().phase == 'pending_confirmation'
        assert not self.started
        self.started = True
        self.fixture.events.append('trial-start')
        return True

    def poll(self):
        return self.status

    def stop(self):
        self.fixture.events.append('trial-stop')
        return not self.started or self.stop_ok


class Fixture:
    def __init__(self, tmp_path):
        self.root = tmp_path / 'system'
        self.bootdir = self.root / 'boot/firmware'
        self.bootdir.mkdir(parents=True)
        self.player = self.root / 'player.toml'
        self.player.write_text('[display]\ncontroller = "ssd1327"\n')
        (self.bootdir / 'config.txt').write_text('dtparam=spi=on\n' + boot_config.BEGIN +
            '\n[all]\ngpio=12=op,dh\ngpio=13=op,dl\ngpio=24=op,dh\n' + boot_config.END + '\n')
        self.renderer = self.root / backup.SHUTDOWN_DISPLAY
        self.renderer.parent.mkdir(parents=True)
        self.renderer.write_bytes(b'\x7fELFold renderer')
        self.renderer.chmod(0o755)
        self.hook = self.root / backup.HOOK_DIRECTORY / 'sonoscdplayer-final-screen'
        self.hook.parent.mkdir(parents=True)
        shutil.copyfile(runtime.HOOK_SOURCE, self.hook)
        self.hook.chmod(0o755)
        directory = tmp_path / 'state'
        directory.mkdir(mode=0o700)
        self.store = TransitionStore(directory)
        self.boot_id = str(uuid.uuid4())
        self.old = DisplayPins()
        self.candidate = replace(self.old, controller='ssd1351', rotation=90,
                                 rst_pin=23, adopt_boot_splash=True)
        self.permit = tmp_path / 'gate' / gate.PERMIT
        cgroups = tmp_path / 'cgroups'
        cgroups.mkdir()
        (cgroups / 'cgroup.controllers').touch()
        self.events = []
        self.overrides = {}
        self.start_ok = self.poweroff_ok = self.swap_ok = self.dry_run_ok = True
        self.dry_run_output = (
            'phase=swap_wait language=de backend=ssd1327 128x128 format=gray4-packed size=8192 '
            'config_version=1 interface=spi spi_bus=0 spi_device=0 dc_pin=25 rst_pin=24 '
            'spi_hz=2000000 rotation=0 color_order=rgb')
        self.units = self.root / 'etc/systemd/system'
        for unit in gate.UNITS:
            if unit == 'sonoscdplayer-exitrd.service':
                continue
            relative = Path(unit + '.d/50-display-transition-gate.conf')
            path = self.units / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(runtime.GATE_SOURCE / relative, path)
        self.gate = gate.ServiceGate(directory=self.permit.parent, cgroups=cgroups,
                                     run=self.systemctl)

    def systemctl(self, args, **kwargs):
        assert args[0] == '/usr/bin/systemctl'
        command = args[1]
        # No transition path may query, stop or start independent services.
        assert not {'sonoscdplayer.target', 'sonoscdplayer-player.service',
                    'sonoscdplayer-web.service', 'ssh.service'}.intersection(args[2:])
        if command == 'show':
            unit = args[-1]
            relative = Path(unit + '.d/50-display-transition-gate.conf')
            values = dict(LoadState='loaded', ActiveState='inactive', Job='0',
                          MainPID='0', ControlPID='0', ControlGroup='', KillMode='control-group',
                          SendSIGKILL='yes', NeedDaemonReload='no',
                          DropInPaths=str(self.units / relative))
            if unit == 'sonoscdplayer-exitrd.service':
                values['LoadState'] = 'not-found'
            values.update(self.overrides.get(unit, {}))
            return SimpleNamespace(returncode=0, stdout='\n'.join(f'{k}={v}' for k, v in values.items()))
        if command == 'is-enabled':
            enabled = args[-1] == 'apds9306d.service'
            return SimpleNamespace(returncode=0 if enabled else 1,
                                   stdout='enabled\n' if enabled else 'disabled\n')
        if command == 'stop':
            assert not self.permit.exists()
            self.events.append('stop-units')
            return SimpleNamespace(returncode=0, stdout='')
        if command == 'start':
            assert self.permit.is_file()
            assert args[2] == '--no-block'
            self.events.append(tuple(args[3:]))
            return SimpleNamespace(returncode=0 if self.start_ok else 1, stdout='')
        if command == 'poweroff':
            assert args[2:] == ['--no-block']
            assert not self.permit.exists()
            self.events.append('poweroff')
            return SimpleNamespace(returncode=0 if self.poweroff_ok else 1, stdout='')
        pytest.fail('unexpected systemctl call: ' + str(args))

    def spawn(self, args, **kwargs):
        assert args[:2] == [str(self.renderer), 'swap_wait']
        dry = '--dry-run' in args
        if not dry:
            assert not self.permit.exists()
            assert self.store.load().phase == 'armed'
        self.events.append('swap-dry-run' if dry else 'swap')
        ok = self.dry_run_ok if dry else self.swap_ok
        return SimpleNamespace(wait=lambda timeout: 0 if ok else 1,
                               communicate=lambda timeout: (self.dry_run_output, None),
                               returncode=0 if ok else 1, stdout=None)

    def adapter(self, status='passed', *, new_boot=False):
        if new_boot:
            self.boot_id = str(uuid.uuid4())
        coordinator = DisplayCoordinator(self.store, boot_id=self.boot_id,
            player_config=self.player, boot_directory=self.bootdir, system_root=self.root,
            clock=lambda: 100, sleep=lambda _: pytest.fail('unexpected wait'))
        return runtime.RuntimeCoordinator(coordinator, self.gate, Trial(self, status), spawn=self.spawn)

    def prepare(self):
        initial = self.store.initialize(self.old)
        def build(args, *, cwd, env, check):
            name = Path(args[1]).name
            if name == 'boot_config.py':
                Path(args[args.index('--output') + 1]).write_text('candidate firmware\n')
            elif name == 'build_shutdown_renderer.sh':
                output = Path(env['BUILD_DIR'])
                output.mkdir(parents=True, exist_ok=True)
                (output / 'sonoscdplayer-shutdown-display').write_bytes(b'\x7fELFnew renderer')
            else:
                pytest.fail('unexpected build: ' + str(args))
        return self.adapter().coordinator.prepare(initial, self.candidate, run=build)

    def arm(self):
        prepared = self.prepare()
        assert self.adapter().boot().action == 'preparation_pending'
        assert self.permit.exists()
        result = self.adapter().arm(prepared)
        assert result.action == 'poweroff_requested'
        assert result.state.phase == 'armed'
        assert self.events[-3:] == ['swap', 'trial-stop', 'poweroff']
        assert not self.permit.exists()
        return result.state


@pytest.fixture
def f(tmp_path):
    return Fixture(tmp_path)


def test_no_state_never_releases(f):
    assert f.adapter().boot().action == 'initial_configuration_required'
    assert f.store.load() is None
    assert not f.permit.exists()
    assert not any(isinstance(event, tuple) for event in f.events)


def test_confirmed_release_starts_only_enabled_optional_units(f):
    f.store.initialize(f.old)
    assert f.adapter().boot().action == 'normal_ready'
    assert f.permit.is_file() and f.permit.stat().st_mode & 0o777 == 0o600
    assert f.events[-1] == (*gate.REQUIRED, 'apds9306d.service')
    assert 'stop-units' not in f.events


def test_prepared_boot_does_not_stop_hardware(f):
    prepared = f.store.prepare(f.store.initialize(f.old), f.candidate, boot_id=f.boot_id)
    assert f.adapter().boot().action == 'preparation_pending'
    assert f.store.load() == prepared
    assert f.permit.exists()
    assert 'stop-units' not in f.events
    assert 'trial-start' not in f.events and 'poweroff' not in f.events


def test_repeated_boot_with_live_permit_still_quiesces(f):
    f.store.initialize(f.old)
    assert f.adapter().boot().action == 'normal_ready'
    f.events.clear()
    assert f.adapter().boot().action == 'normal_ready'
    assert 'stop-units' in f.events
    assert f.permit.exists()


def test_changed_confirmed_config_does_not_release(f):
    f.store.initialize(f.old)
    f.player.write_text('[display]\ncontroller = "ssd1351"\n')
    with pytest.raises(TransitionError, match='differs'):
        f.adapter().boot()
    assert not f.permit.exists()
    assert 'stop-units' not in f.events
    assert not any(isinstance(event, tuple) for event in f.events)


def test_real_arm_and_successful_trial(f):
    f.arm()
    f.events.clear()
    result = f.adapter(new_boot=True).boot()
    assert result.action == 'confirmed' and result.state.confirmed == f.candidate
    assert f.store.load() == result.state
    assert f.permit.exists() and 'trial-start' in f.events
    assert 'swap' not in f.events and 'poweroff' not in f.events
    assert f.renderer.read_bytes() == b'\x7fELFnew renderer'
    assert (f.bootdir / 'config.txt').read_text() == 'candidate firmware\n'
    assert f.hook.read_bytes() == runtime.HOOK_SOURCE.read_bytes()


@pytest.mark.parametrize('status', ['failed', 'timed_out', 'exited'])
def test_real_rollback_never_starts_native_output(f, status):
    f.arm()
    f.events.clear()
    result = f.adapter(status, new_boot=True).boot()
    assert result.action == 'headless_recovery' and result.state.phase == 'restored'
    assert not f.permit.exists()
    assert not f.renderer.stat().st_mode & 0o111
    assert not f.hook.stat().st_mode & 0o111
    assert 'swap' not in f.events and 'swap-dry-run' not in f.events
    assert 'poweroff' not in f.events


def test_return_requires_local_verification(f):
    f.arm()
    restored = f.adapter('failed', new_boot=True).boot().state
    f.events.clear()
    adapter = f.adapter(new_boot=True)
    assert adapter.boot().action == 'return_verification_required'
    assert not f.permit.exists()
    assert 'trial-start' not in f.events and 'poweroff' not in f.events
    with pytest.raises(TransitionError):
        adapter.finish_return(restored, physical_verified=False)
    assert not f.permit.exists()
    assert adapter.finish_return(restored, physical_verified=True).action == 'normal_ready'
    assert f.permit.exists() and f.hook.stat().st_mode & 0o100


def test_same_boot_armed_stays_closed(f):
    f.arm()
    f.events.clear()
    assert f.adapter().boot().action == 'armed_shutdown_required'
    assert not f.permit.exists() and 'trial-start' not in f.events
    assert 'swap' not in f.events and 'poweroff' not in f.events


def test_unreaped_trial_blocks_rollback_and_poweroff(f):
    f.arm()
    f.events.clear()
    adapter = f.adapter('failed', new_boot=True)
    adapter.trial.stop_ok = False
    with pytest.raises(TransitionError):
        adapter.boot()
    assert f.store.load().phase == 'rollback_required'
    assert not f.permit.exists() and 'poweroff' not in f.events
    assert f.renderer.read_bytes() == b'\x7fELFnew renderer'


def test_unknown_legacy_hook_refuses_arming(f):
    prepared = f.prepare()
    f.hook.write_bytes(b'\x7fELFlegacy native hook')
    with pytest.raises(TransitionError, match='migration'):
        f.adapter().arm(prepared)
    assert f.store.load() == prepared
    assert 'swap-dry-run' not in f.events and 'poweroff' not in f.events


def test_duplicate_guarded_hooks_are_rejected(f):
    f.store.initialize(f.old)
    copy = f.hook.with_name('sonoscdplayer-another-hook')
    shutil.copyfile(f.hook, copy)
    copy.chmod(0o755)
    with pytest.raises(TransitionError, match='multiple'):
        f.adapter().boot()
    assert not f.permit.exists()


def test_exitrd_remains_unsupported(f):
    f.store.initialize(f.old)
    f.player.write_text(f.player.read_text() + '\n[service]\nexperimental_safe_screen = true\n')
    with pytest.raises(TransitionError, match='exitrd'):
        f.adapter().boot()
    assert not f.permit.exists()


@pytest.mark.parametrize('problem', ['changed', 'reload', 'additional'])
def test_unreviewed_gate_configuration_refused(f, problem):
    f.store.initialize(f.old)
    unit = 'sonoscdplayer-oled.service'
    path = f.units / (unit + '.d/50-display-transition-gate.conf')
    if problem == 'changed':
        path.write_text('[Service]\nKillMode=process\n')
    elif problem == 'reload':
        f.overrides[unit] = {'NeedDaemonReload': 'yes'}
    else:
        f.overrides[unit] = {'DropInPaths': str(path) + ' /extra.conf'}
    with pytest.raises(TransitionError):
        f.adapter().boot()
    assert not f.permit.exists()
    assert 'stop-units' not in f.events


def test_start_failure_revokes_permit_and_stops_queued_units(f):
    f.store.initialize(f.old)
    f.start_ok = False
    with pytest.raises(TransitionError, match='start jobs'):
        f.adapter().boot()
    assert not f.permit.exists()
    assert f.events.count('stop-units') == 1


def test_stale_ready_result_cannot_release(f):
    initial = f.store.initialize(f.old)
    f.store.prepare(initial, f.candidate, boot_id=f.boot_id)
    with pytest.raises(TransitionError, match='stale'):
        f.adapter()._release(BootResult('normal_ready', initial))
    assert not f.permit.exists()


def test_native_swap_unsupported_does_not_arm(f):
    state = f.prepare()
    f.dry_run_ok = False
    with pytest.raises(TransitionError, match='swap_wait'):
        f.adapter().arm(state)
    assert f.store.load() == state and 'poweroff' not in f.events


def test_failed_swap_after_arm_stays_gated(f):
    state = f.prepare()
    f.swap_ok = False
    with pytest.raises(TransitionError, match='instruction'):
        f.adapter().arm(state)
    assert f.store.load().phase == 'armed'
    assert not f.permit.exists() and 'poweroff' not in f.events


def test_recovery_restart_does_not_poweroff_or_retry(f):
    f.arm()
    f.events.clear()
    f.poweroff_ok = False
    result = f.adapter('failed', new_boot=True).boot()
    assert result.action == 'headless_recovery'
    f.events.clear()
    assert f.adapter().boot() == result
    assert 'poweroff' not in f.events and 'trial-start' not in f.events
    assert f.store.load().phase == 'restored' and not f.permit.exists()


def test_runtime_lock_rejects_second_invocation(f):
    with runtime.runtime_lock(f.store):
        with pytest.raises(TransitionError, match='already running'):
            f.adapter().boot()
    assert not f.events


@pytest.mark.parametrize('verb,phase', [('poweroff', 'final'), ('reboot', 'reboot'),
                                      ('halt', None), ('kexec', None)])
def test_late_hook_requires_permit(tmp_path, verb, phase):
    permit = tmp_path / 'normal-ready'
    log = tmp_path / 'log'
    renderer = tmp_path / 'renderer'
    renderer.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "' + str(log) + '"\n')
    renderer.chmod(0o755)
    # Use the exact shell logic with temporary paths, not live system files.
    source = runtime.HOOK_SOURCE.read_text().replace(
        '/run/sonoscdplayer-display-gate/normal-ready', str(permit)).replace(
        '/usr/local/libexec/sonoscdplayer-shutdown-display', str(renderer))
    hook = tmp_path / 'hook'
    hook.write_text(source)
    subprocess.run(['/bin/sh', str(hook), verb], check=True, timeout=3)
    assert not log.exists()
    permit.touch()
    subprocess.run(['/bin/sh', str(hook), verb], check=True, timeout=3)
    if phase:
        assert log.read_text() == phase + '\n'
    else:
        assert not log.exists()


def test_wrong_native_backend_does_not_arm(f):
    state = f.prepare()
    f.dry_run_output = f.dry_run_output.replace('backend=ssd1327', 'backend=ssd1351')
    with pytest.raises(TransitionError, match='swap_wait'):
        f.adapter().arm(state)
    assert f.store.load() == state and 'poweroff' not in f.events


@pytest.mark.parametrize('reapable', [True, False])
def test_native_swap_timeout_is_bounded(f, reapable):
    state = f.prepare()
    adapter = f.adapter()
    real_spawn = adapter.spawn
    timeouts = []

    def spawn(args, **kwargs):
        if '--dry-run' in args:
            return real_spawn(args, **kwargs)
        def wait(timeout):
            timeouts.append(timeout)
            if timeout == 5 or not reapable:
                raise subprocess.TimeoutExpired(args, timeout)
            return -9
        return SimpleNamespace(wait=wait, kill=lambda: f.events.append('kill-swap'))

    adapter.spawn = spawn
    with pytest.raises(TransitionError):
        adapter.arm(state)
    assert timeouts == [5, 1]
    assert 'kill-swap' in f.events and 'poweroff' not in f.events
    assert f.store.load().phase == 'armed' and not f.permit.exists()

@pytest.mark.parametrize('old,new', [
    (' dc_pin=25', ' dc_pin=22'), (' rst_pin=24', ' rst_pin=27'),
    (' spi_hz=2000000', ' spi_hz=4000000'), (' rotation=0', ' rotation=90'),
    (' color_order=rgb', ' color_order=bgr'), (' spi_bus=0', ' spi_bus=1'),
    (' spi_device=0', ' spi_device=1'), (' interface=spi', ' interface=i2c'),
    (' config_version=1', ''), (' dc_pin=25', ' dc_pin=25 dc_pin=22'),
])
def test_stale_native_metadata_does_not_arm(f, old, new):
    state = f.prepare()
    f.dry_run_output = f.dry_run_output.replace(old, new)
    with pytest.raises(TransitionError, match='swap_wait'):
        f.adapter().arm(state)
    assert f.store.load() == state
    assert 'swap' not in f.events and 'poweroff' not in f.events


@pytest.mark.parametrize('action', ['headless_recovery', 'return_verification_required'])
def test_recovery_sync_runs_outside_locks_and_stops_after_return(f, action):
    f.arm()
    result = f.adapter('failed', new_boot=True).boot()
    if action == 'return_verification_required':
        result = f.adapter(new_boot=True).boot()
    assert result.action == action
    calls = []

    def sync():
        with runtime.runtime_lock(f.store), runtime.monitor.coordinator_lock(f.store):
            calls.append('sync')

    def sleep(seconds):
        calls.append(seconds)
        if calls.count('sync') == 3:
            # A real return requires another boot and local verification.
            f.adapter(new_boot=True).finish_return(result.state, physical_verified=True)

    runtime.sync_during_recovery(f.store, result, sync=sync, sleep=sleep)
    assert calls == ['sync', 2, 'sync', 2, 'sync', 2]
    assert f.store.load().phase == 'confirmed'
    assert f.permit.exists()
