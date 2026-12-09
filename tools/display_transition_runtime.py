#!/usr/bin/env python3
"""Opt-in runtime adapter for the cold display transition coordinator.

Deploy only with the reviewed gate drop-ins, guarded late hook (if any), and
an administrator-owned code/interpreter tree. The boot service owns the
entire worker cgroup, including explicitly requested return tests.
"""
from contextlib import contextmanager
import argparse
import fcntl
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tomllib
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'src'))

from tools import display_service_gate as services
from tools import monitor_display_transition as monitor
from tools import rollback_display_transition as recovery
from tools.coordinate_display_transition import DisplayCoordinator
from tools.display_trial_process import TrialProcess
from tools.native_display_metadata import matches_swap_metadata
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.runtime import backend_for
from sonoscdplayer.hardware.displays.pins import load_display_pins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore

STATE_DIRECTORY = Path('/var/lib/sonoscdplayer-display-transition')
GATE_SOURCE = ROOT / 'systemd/display-transition-gate'
HOOK_SOURCE = GATE_SOURCE / 'late-shutdown-hook'
SUPERVISOR = 'sonoscdplayer-display-transition.service'
READY_ACTIONS = {'normal_ready', 'preparation_pending', 'confirmed'}
# Early LED belongs to the early boot transaction. Never start it behind the
# regular LED frontend; exitrd is deliberately unsupported.
OPTIONAL_START = tuple(unit for unit in services.OPTIONAL if unit not in (
    'sonoscdplayer-early-power-led.service', 'sonoscdplayer-exitrd.service'))


@contextmanager
def runtime_lock(store):
    """Serialize complete runtime invocations, including monitor lock handoff.

    Administrative entry points must take this lock before the coordinator
    lock. Never unlink the lock file. Existing coordinator primitives retain
    their own shorter lock; do not acquire it across coordinator.boot().
    """
    directory = os.open(store.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        TransitionStore._private(directory, directory=True)
        fd = os.open('runtime.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW |
                     os.O_NONBLOCK, 0o600, dir_fd=directory)
        try:
            TransitionStore._private(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise TransitionError('display runtime already running') from exc
            yield
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def _trusted_file(path, limit=backup.MAX_FILE_BYTES):
    data, info = backup._read_file(path, limit)
    if (info.st_uid != os.geteuid() or info.st_mode & 0o7022 or info.st_nlink != 1):
        raise TransitionError('unsafe privileged artifact: ' + str(path))
    return data, info


class RuntimeCoordinator:
    """Connect the gate, worker, coordinator, and explicit poweroff adapter."""

    def __init__(self, coordinator, gate, trial, *, spawn=subprocess.Popen):
        self.coordinator, self.gate, self.trial = coordinator, gate, trial
        self.store = coordinator.store
        self.root = Path(coordinator.paths['system_root'])
        self.spawn = spawn

    def _verify_dropins(self):
        """Refuse stale manager state, unexpected overrides, or modified drop-ins.

        The base units and the administrator-owned installation are trusted.
        A name in DropInPaths alone is not evidence of the reviewed contents.
        """
        installed = {}
        for unit in services.UNITS:
            values = self.gate._properties(unit)
            if values is None:
                continue
            if values.get('NeedDaemonReload') != 'no':
                raise TransitionError('systemd daemon-reload required: ' + unit)
            if values['LoadState'] != 'masked':
                paths = values.get('DropInPaths', '').split()
                relative = Path(unit + '.d/50-display-transition-gate.conf')
                if len(paths) != 1 or not paths[0].endswith('/' + str(relative)):
                    raise TransitionError('unreviewed display gate drop-ins: ' + unit)
                path = Path(paths[0])
                if not path.is_absolute() or _trusted_file(path, 65536)[0] != (
                        GATE_SOURCE / relative).read_bytes():
                    raise TransitionError('display gate drop-in differs: ' + unit)
            installed[unit] = values['LoadState']
        return installed

    def _verify_shutdown_environment(self):
        """No executable legacy hook may bypass the gate during a trial.

        The opt-in shell hook is copied unchanged by staging. Native ELF hooks
        from older installations require manual migration before preparation.
        An absent permit always suppresses late output, even if /run is gone.
        """
        if any(backup._exists(self.root / name) for name in (
                backup.EXITRD, 'run/initramfs/shutdown',
                'etc/systemd/system/sonoscdplayer-exitrd.service')):
            raise TransitionError('experimental exitrd must remain disabled')
        player = Path(self.coordinator.paths['player_config'])
        if player.exists():
            document = tomllib.loads(backup._read_file(player)[0].decode('utf-8'))
            service = document.get('service', {})
            if not isinstance(service, dict) or service.get('experimental_safe_screen', False) is not False:
                raise TransitionError('experimental exitrd must remain disabled')
        hooks = self.root / backup.HOOK_DIRECTORY
        count = 0
        if backup._exists(hooks):
            if not hooks.is_dir():
                raise TransitionError('invalid shutdown hook directory')
            for path in hooks.glob('sonoscdplayer-*'):
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    raise TransitionError('unexpected shutdown hook type: ' + path.name)
                if info.st_mode & 0o111:
                    count += 1
                    if _trusted_file(path)[0] != HOOK_SOURCE.read_bytes():
                        raise TransitionError('legacy shutdown hook requires migration: ' + path.name)
        if count > 1:
            raise TransitionError('multiple executable project shutdown hooks')

    def quiesce(self):
        # Close before any stop action; the optional shutdown services check
        # the same permit in ExecStop. An unreaped worker forbids recovery.
        self.gate.close()
        self._verify_dropins()
        return self.trial.stop() is True and self.gate.quiesce() is True

    def _poweroff(self):
        state = self.store.load()
        if (state is None or state.phase != 'armed' or
                state.boot_id != self.coordinator.boot_id or
                backup._exists(self.gate.directory / services.PERMIT) or
                self.trial.stop() is not True):
            return False
        self._verify_shutdown_environment()
        # Request only: success is not evidence that power has been removed.
        return self.gate._systemctl('poweroff', '--no-block', timeout=5).returncode == 0

    def _native_swap(self, *, dry_run=False):
        renderer = self.root / backup.SHUTDOWN_DISPLAY
        _, info = _trusted_file(renderer)
        if not info.st_mode & 0o100:
            raise TransitionError('native swap renderer is not executable')
        args = [str(renderer), 'swap_wait'] + (['--dry-run'] if dry_run else [])
        process = self.spawn(args, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE if dry_run else subprocess.DEVNULL,
                             text=True, close_fds=True)
        try:
            if dry_run:
                output, _ = process.communicate(timeout=5)
                state = self.store.load()
                if state is None or state.phase != 'prepared':
                    return False
                spec = backend_for(state.confirmed.controller)
                return process.returncode == 0 and matches_swap_metadata(
                    output, state.confirmed, spec)
            return process.wait(timeout=5) == 0
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired as exc:
                raise TransitionError('native swap renderer did not exit') from exc
            return False
        finally:
            if dry_run and process.stdout is not None:
                process.stdout.close()

    def _start_units(self, installed):
        if any(installed.get(unit) != 'loaded' for unit in services.REQUIRED):
            raise TransitionError('required hardware services are not available')
        # The target is already independent of the display permit. Start
        # skipped hardware units explicitly, without touching playback.
        units = list(services.REQUIRED)
        for unit in OPTIONAL_START:
            if installed.get(unit) != 'loaded':
                continue
            result = self.gate._systemctl('is-enabled', unit)
            enabled = result.stdout.strip()
            if enabled in ('enabled', 'enabled-runtime') and result.returncode == 0:
                units.append(unit)
            elif enabled not in ('disabled', 'static', 'indirect', 'masked',
                                 'masked-runtime', 'linked', 'linked-runtime', 'generated', 'transient') or result.returncode not in (0, 1):
                raise TransitionError('cannot determine optional service enablement: ' + unit)
        return units

    def _release(self, result):
        """Publish boot-local permission only for the exact validated state.

        Hold the coordinator lock across revalidation and start-job submission.
        Do not claim that the queued services are healthy or fully started.
        """
        with monitor.coordinator_lock(self.store):
            self.coordinator._check(result.state)
            if result.action not in READY_ACTIONS or result.state is None:
                raise TransitionError('normal operation is not authorized')
            phase = 'prepared' if result.action == 'preparation_pending' else 'confirmed'
            if result.state.phase != phase or result.adopt_boot_splash is not False:
                raise TransitionError('invalid normal-operation result')
            self.coordinator._check_confirmed(result.state)
            self._verify_shutdown_environment()
            installed = self._verify_dropins()
            units = self._start_units(installed)
            if self.trial.stop() is not True:
                raise TransitionError('local trial is still running')
            # Also cover restart after an uncertain state replacement/fsync.
            with self.store._locked() as directory:
                if self.store._read(directory) != result.state:
                    raise TransitionError('state changed before release')
                os.fsync(directory)
            self.gate.close()
            try:
                directory = os.open(self.gate.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    TransitionStore._private(directory, directory=True)
                    fd = os.open(services.PERMIT, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                 os.O_NOFOLLOW, 0o600, dir_fd=directory)
                    os.close(fd)
                finally:
                    os.close(directory)
                if self.gate._systemctl('start', '--no-block', *units, timeout=5).returncode:
                    raise TransitionError('normal service start jobs were not accepted')
            except BaseException:
                # Some jobs could already have been queued; close and stop again.
                if self.quiesce() is not True:
                    raise TransitionError('failed to quiesce after service release error')
                raise

    def boot(self):
        """One supervised boot invocation. Missing state or return stays gated."""
        with runtime_lock(self.store):
            # A cold normal boot has no permit yet, so the installed gates
            # already prevent hardware consumers from starting. Do not stop
            # every unit merely to release it again. A repeated invocation
            # with a live permit or an unfinished transition still quiesces.
            had_permit = backup._exists(self.gate.directory / services.PERMIT)
            self.gate.close()
            try:
                state = self.store.load()
                if (had_permit or state is None or
                        state.phase not in ('confirmed', 'prepared')):
                    monitor._require_quiescence(self.quiesce)
                self._verify_shutdown_environment()
                result = self.coordinator.boot(
                    quiesce=self.quiesce, start_trial=self.trial.start,
                    poll_trial=self.trial.poll)
                if result.action in READY_ACTIONS:
                    self._release(result)
                return result
            except BaseException:
                self.gate.close()
                if self.trial.stop() is not True:
                    raise TransitionError('cannot reap local display trial')
                raise

    def arm(self, expected):
        """Explicit administrator action under the existing runtime lock."""
        with runtime_lock(self.store):
            return self._arm_locked(expected)

    def _arm_locked(self, expected):
        """Arm while the caller already holds runtime_lock.

        A failed instruction after arming leaves the system gated. Never
        attempt to cancel or automatically retry an armed transition.
        """
        self.coordinator._check(expected)
        if expected is None or expected.phase != 'prepared' or expected.boot_id != self.coordinator.boot_id:
            raise TransitionError('arming requires preparation in this boot')
        self._verify_shutdown_environment()
        self._verify_dropins()
        if self._native_swap(dry_run=True) is not True:
            raise TransitionError('installed renderer lacks matching swap_wait build metadata')
        return self.coordinator.arm_and_poweroff(
            expected, quiesce=self.quiesce, show_swap=self._native_swap,
            poweroff=self._poweroff)

    def verify_return(self, expected):
        """One explicitly requested local test of the restored original panel.

        Keep the worker inside the existing supervisor cgroup. The runtime
        lock excludes preparation, setup and other return attempts. Only a
        passing, reaped worker permits final restoration and service release.
        """
        with runtime_lock(self.store):
            self.coordinator._check(expected)
            if (expected is None or expected.phase != 'restored' or
                    expected.boot_id == self.coordinator.boot_id):
                raise TransitionError('return verification requires a subsequent boot')
            self.gate.close()
            self._verify_shutdown_environment()
            monitor._require_quiescence(self.quiesce)
            # The return test must start with the exact neutral recovery
            # artifacts, not a half-finished restoration or changed wiring.
            _, plan = recovery._plan(self.store, expected, neutral=True,
                                      **self.coordinator.paths)
            if any(wanted != current for _, _, wanted, current in plan.values()):
                raise TransitionError('restored artifacts differ; recovery required')
            deadline = self.coordinator.clock() + monitor.TRIAL_TIMEOUT_NS
            passed = False
            next_sync = self.coordinator.clock()
            try:
                if self.trial.start_return(expected, deadline) is not True:
                    return False
                while self.coordinator.clock() < deadline:
                    self.coordinator._check(expected)
                    if self.coordinator.clock() >= next_sync:
                        os.sync()
                        next_sync = self.coordinator.clock() + 2_000_000_000
                    status = self.trial.poll()
                    now = self.coordinator.clock()
                    if now >= deadline:
                        break
                    if status != 'pending':
                        passed = status == 'passed'
                        break
                    self.coordinator.sleep(min(monitor.POLL_NS, deadline - now) / 1_000_000_000)
            finally:
                if self.trial.stop() is not True:
                    raise TransitionError('cannot reap local return test')
            if not passed or self.coordinator.clock() >= deadline:
                return False
            result = self.coordinator.finish_return(
                expected, physical_verified=True, quiesce=self.quiesce)
            self._release(result)
            return True

    def finish_return(self, expected, *, physical_verified):
        """Only a trusted local verification adapter may call this method."""
        with runtime_lock(self.store):
            self.gate.close()
            self._verify_shutdown_environment()
            result = self.coordinator.finish_return(
                expected, physical_verified=physical_verified, quiesce=self.quiesce)
            self._release(result)
            return result


def initialize_confirmed(store, player_config):
    """Record the installed display explicitly confirmed by the administrator.

    This is a one-time setup action, not a hardware test or recovery command.
    Never infer a confirmed display from missing state during boot.
    """
    store.directory.mkdir(mode=0o700, exist_ok=True)
    with runtime_lock(store):
        if store.load() is not None:
            raise TransitionError('display transition state already exists')
        # An absent record with leftover transition files is not a fresh setup.
        if any(path.name not in ('runtime.lock', 'transition.lock')
               for path in store.directory.iterdir()):
            raise TransitionError('existing display transition files require recovery')
        return store.initialize(load_display_pins(player_config))


def sync_during_recovery(store, result, *, sync=os.sync, sleep=time.sleep, on_wait=None):
    """Flush immediately, then every two seconds until recovery is completed.

    Called after boot() has returned and released its runtime/coordinator
    locks. Each state read releases its short lock before sync or sleep.
    Never start the loop for a normal boot or a successful trial.
    """
    if result.action not in ('headless_recovery', 'return_verification_required'):
        return
    if result.state is None or result.state.phase != 'restored':
        raise TransitionError('invalid headless recovery state')
    while store.load() == result.state:
        sync()
        if on_wait is not None and result.action == 'return_verification_required':
            on_wait()
            if store.load() != result.state:
                break
        sleep(2)


class ReturnRequest:
    """Coalesce explicit SIGUSR1 requests only while awaiting physical return.

    The signal handler never touches state, GPIO or systemd. Signals arriving
    before recovery is ready or during a test are ignored, not queued.
    """

    def __init__(self):
        self.accepting = False
        self.requested = False

    def receive(self, signum, frame):
        if self.accepting:
            self.requested = True

    def serve(self, adapter, result):
        if self.requested:
            self.accepting = False
            self.requested = False
            try:
                print('Testing the restored original display locally.', flush=True)
                if adapter.verify_return(result.state):
                    print('Original display verified; normal service starts requested.', flush=True)
                else:
                    print('Return test failed; recovery remains active. Request another test explicitly.', flush=True)
            finally:
                self.accepting = True


def request_return(store, boot_id, gate):
    """Ask the already running supervisor to test the original panel once."""
    state = store.load()
    if state is None or state.phase != 'restored' or state.boot_id == boot_id:
        raise TransitionError('Reinstall the original display with power disconnected, then boot before requesting verification')
    result = gate._systemctl('kill', '--kill-who=main', '--signal=SIGUSR1', SUPERVISOR)
    if result.returncode:
        raise TransitionError('Could not request the local return test; check the display supervisor journal')
    print('Return test requested. Complete both tasks on the original display; check the supervisor journal for the outcome.', flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--boot', action='store_true')
    action.add_argument('--initialize-confirmed', action='store_true',
                        help='Record the installed display after verifying it works')
    action.add_argument('--verify-return', action='store_true',
                        help='Request a local test after reinstalling the original display with power disconnected and booting')
    parser.add_argument('--service-user')
    parser.add_argument('--trial-python', type=Path)
    parser.add_argument('--trial-checkout', type=Path)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        parser.error('the display runtime requires root')
    from sonoscdplayer.system import config_paths
    store = TransitionStore(STATE_DIRECTORY)
    player = config_paths.player_config()
    if args.initialize_confirmed:
        if any(value is not None for value in (args.service_user, args.trial_python,
                                               args.trial_checkout)):
            parser.error('trial options require --boot')
        initialize_confirmed(store, player)
        print('Initial display configuration recorded; no services changed.', flush=True)
        return 0
    if args.verify_return:
        if any(value is not None for value in (args.service_user, args.trial_python,
                                               args.trial_checkout)):
            parser.error('trial options require --boot')
        try:
            request_return(store, Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                           services.ServiceGate())
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            parser.error(str(exc))
        return 0
    if not args.service_user or args.trial_python is None or args.trial_checkout is None:
        parser.error('--boot requires --service-user, --trial-python and --trial-checkout')
    if not args.trial_python.is_absolute() or not args.trial_checkout.is_absolute():
        parser.error('trial Python and checkout must be absolute paths')
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    coordinator = DisplayCoordinator(store, boot_id=boot_id, player_config=player,
                                     boot_directory=Path('/boot/firmware'), system_root=Path('/'))
    trial = TrialProcess(store, boot_id=boot_id, player_config=player,
                         interface_config=config_paths.interface_config(),
                         service_user=args.service_user, python=args.trial_python,
                         worker_script=args.trial_checkout / 'tools/display_trial_process.py')
    adapter = RuntimeCoordinator(coordinator, services.ServiceGate(), trial)
    requests = ReturnRequest()
    previous_handler = signal.signal(signal.SIGUSR1, requests.receive)
    try:
        result = adapter.boot()
        print('display runtime:', result.action, flush=True)
        requests.accepting = result.action == 'return_verification_required'
        if requests.accepting:
            print('Original display return requires --verify-return after physical reinstallation.', flush=True)
        sync_during_recovery(store, result, on_wait=lambda: requests.serve(adapter, result))
    finally:
        requests.accepting = False
        signal.signal(signal.SIGUSR1, previous_handler)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
