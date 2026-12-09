"""Supervise a single isolated local display trial (Linux only).

The privileged coordinator owns the transition lock and gates all competing
consumers. The future systemd service MUST kill its entire control group on
exit/restart, including any surviving trial worker, before recovery starts.
The worker runs as the normal service user and never opens privileged state.
No service, firmware or state changes are made by this module.
"""
from __future__ import annotations

import argparse
import ctypes
from dataclasses import asdict
import json
import logging
import os
from pathlib import Path
import pwd
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]

# Exit status is private to a freshly spawned child, never a shared result file.
RESULTS = {0: 'passed', 10: 'failed', 11: 'timed_out'}


def boottime_ns():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


class TrialProcess:
    """Callbacks for DisplayCoordinator.boot; construct once per invocation.

    start() is called only after the monitor's durable claim. stop() must
    succeed before the caller restores any artifacts. An unreapable child
    is an error, not evidence of quiescence. No retry of a candidate trial.
    A return test requires a separate explicit request in a later boot.
    """

    def __init__(self, store, *, boot_id, player_config, interface_config,
                 language=None, clock=boottime_ns, python=None, service_user=None,
                 worker_script=None):
        self.store = store
        self.boot_id = boot_id
        self.player_config = Path(player_config).absolute()
        self.interface_config = Path(interface_config).absolute()
        self.language = language
        self.clock = clock
        self.python = Path(python) if python is not None else None
        self.service_user = service_user
        self.worker_script = Path(worker_script) if worker_script is not None else None
        self.process = None
        self.state = None
        self.deadline_ns = None
        self.attempted = False
        self.stopped = False

    def _launch_options(self):
        # These paths and the account come from the administrator's service
        # configuration, not from the candidate or a UI request. The parent
        # never imports from or executes the application checkout as root.
        if (not self.service_user or self.python is None or self.worker_script is None
                or not self.python.is_absolute() or not self.worker_script.is_absolute()):
            raise ValueError('explicit service user and absolute trial paths required')
        account = pwd.getpwnam(self.service_user)
        if account.pw_uid == 0 or account.pw_gid == 0:
            raise ValueError('display trial requires a non-root service account')
        groups = os.getgrouplist(account.pw_name, account.pw_gid)
        if 0 in groups:
            raise ValueError('display trial service account must not use the root group')
        if os.geteuid() == 0:
            credentials = dict(user=account.pw_uid, group=account.pw_gid, extra_groups=groups)
        elif os.geteuid() == account.pw_uid:
            credentials = {}
        else:
            raise PermissionError('cannot launch trial as a different service user')
        return dict(credentials, cwd=self.worker_script.parents[1], umask=0o077,
                    env={'PATH': '/usr/bin:/bin', 'HOME': account.pw_dir,
                         'USER': account.pw_name, 'LOGNAME': account.pw_name})

    def start(self):
        if self.attempted or self.stopped:
            return False
        self.attempted = True
        state = self.store.load()
        if (state is None or state.phase != 'pending_confirmation' or
                state.boot_id != self.boot_id or self.clock() >= state.deadline_ns):
            return False
        return self._start(state, state.candidate, state.deadline_ns)

    def start_return(self, expected, deadline_ns):
        """Test the restored original panel, never the rejected candidate.

        The runtime has checked the neutral recovery artifacts and received an
        explicit administrator request. A new request may retry a failed return
        test only after its previous worker has exited.
        """
        state = self.store.load()
        if (state is None or state != expected or state.phase != 'restored' or
                state.boot_id == self.boot_id or self.clock() >= deadline_ns or
                (self.process is not None and self.process.poll() is None)):
            return False
        self.attempted = True
        self.stopped = False
        self.process = None
        return self._start(state, state.confirmed, deadline_ns)

    def _start(self, state, display, deadline_ns):
        options = self._launch_options()
        candidate = asdict(display)
        candidate['adopt_boot_splash'] = False
        self.state = state
        self.deadline_ns = deadline_ns
        args = [
            str(self.python), '-I', '-B', str(self.worker_script),
            '--worker', '--parent-pid', str(os.getpid()),
            '--boot-id', self.boot_id, '--candidate', json.dumps(candidate),
            '--deadline-ns', str(deadline_ns),
            '--player-config', str(self.player_config),
            '--interface-config', str(self.interface_config),
        ]
        if self.language is not None:
            args.extend(('--language', self.language))
        self.process = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            close_fds=True, **options)
        return True

    def poll(self):
        if self.process is None or self.stopped:
            return 'exited'
        if self.store.load() != self.state:
            return 'exited'
        if self.clock() >= self.deadline_ns:
            return 'timed_out'
        code = self.process.poll()
        if code is None:
            return 'pending'
        return RESULTS.get(code, 'exited')

    def stop(self):
        """Bounded TERM/KILL escalation; no hardware access by the parent."""
        process = self.process
        if process is None:
            # Boot quiescence also runs before the monitor starts a trial.
            return True
        self.stopped = True
        if process.poll() is not None:
            return True
        try:
            process.terminate()
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                return False
        return process.poll() is not None


def _bind_parent(parent_pid):
    # PR_SET_PDEATHSIG: cover parent death after spawn, including the race
    # before prctl. The service's cgroup is an additional mandatory safeguard.
    if parent_pid <= 1 or os.getppid() != parent_pid:
        raise RuntimeError('trial supervisor is absent')
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'PR_SET_PDEATHSIG failed')
    if os.getppid() != parent_pid:
        raise RuntimeError('trial supervisor exited')


def trial_language(player_config):
    """Use the normal UI preference in the unprivileged worker only."""
    from sonoscdplayer.ui.config import load_ui_config
    from sonoscdplayer.ui.i18n import available_languages
    from sonoscdplayer.ui.language_state import UiState

    # The worker has a clean environment, not the supervisor's StateDirectory.
    saved = UiState().language(available_languages())
    if saved is not None:
        return saved
    try:
        return load_ui_config(Path(player_config).with_name('ui.toml')).language
    except (OSError, ValueError):
        logging.getLogger(__name__).warning('Invalid UI configuration; using English for display trial')
        return 'en'


def worker(args):
    if os.geteuid() == 0:
        raise PermissionError('display trial worker must not run as root')
    _bind_parent(args.parent_pid)
    sys.path.insert(0, str(ROOT / 'src'))
    from sonoscdplayer.hardware.displays.pins import DisplayPins, load_display_pins
    from sonoscdplayer.hardware.inputs.event_engine import load_config
    from sonoscdplayer.ui.display_trial import run_trial
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    if boot_id != args.boot_id:
        raise RuntimeError('stale trial worker invocation')
    if boottime_ns() >= args.deadline_ns:
        return 11
    display = load_display_pins(args.player_config)
    candidate = DisplayPins(**json.loads(args.candidate))
    if candidate.adopt_boot_splash or display != candidate:
        raise RuntimeError('installed trial display configuration differs')
    interface = load_config(args.interface_config)
    # run_trial returns only after hardware cleanup. An exception, signal or
    # unrecognized status cannot produce a successful exit code.
    language = args.language if args.language is not None else trial_language(args.player_config)
    if boottime_ns() >= args.deadline_ns:
        return 11
    status = run_trial(display, interface, deadline_ns=args.deadline_ns, language=language)
    if boottime_ns() >= args.deadline_ns:
        return 11
    return {value: code for code, value in RESULTS.items()}.get(status, 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', action='store_true', required=True)
    parser.add_argument('--parent-pid', type=int, required=True)
    parser.add_argument('--boot-id', required=True)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--deadline-ns', type=int, required=True)
    parser.add_argument('--player-config', type=Path, required=True)
    parser.add_argument('--interface-config', type=Path, required=True)
    parser.add_argument('--language', help='Override the normal UI language preference')
    return worker(parser.parse_args(argv))


if __name__ == '__main__':
    raise SystemExit(main())
