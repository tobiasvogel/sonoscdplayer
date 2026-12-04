"""Supervise a single isolated local display trial (Linux only).

The privileged coordinator owns the transition lock and gates all competing
consumers. The future systemd service MUST kill its entire control group on
exit/restart, including any surviving trial worker, before recovery starts.
No service, firmware or state changes are made by this module.
"""
from __future__ import annotations

import argparse
import ctypes
import os
from pathlib import Path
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
    is an error, not evidence of quiescence. No retry or extended trial.
    """

    def __init__(self, store, *, boot_id, player_config, interface_config,
                 language, clock=boottime_ns, python=sys.executable):
        self.store = store
        self.boot_id = boot_id
        self.player_config = Path(player_config).absolute()
        self.interface_config = Path(interface_config).absolute()
        self.language = language
        self.clock = clock
        self.python = python
        self.process = None
        self.state = None
        self.attempted = False
        self.stopped = False

    def start(self):
        if self.attempted or self.stopped:
            return False
        self.attempted = True
        state = self.store.load()
        if (state is None or state.phase != 'pending_confirmation' or
                state.boot_id != self.boot_id or self.clock() >= state.deadline_ns):
            return False
        self.state = state
        self.process = subprocess.Popen([
            self.python, str(Path(__file__).resolve()),
            '--worker', '--parent-pid', str(os.getpid()),
            '--state-dir', str(self.store.directory.absolute()),
            '--boot-id', self.boot_id, '--transition-id', state.transition_id,
            '--deadline-ns', str(state.deadline_ns),
            '--player-config', str(self.player_config),
            '--interface-config', str(self.interface_config),
            '--language', self.language,
        ], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            close_fds=True)
        return True

    def poll(self):
        if self.process is None or self.stopped:
            return 'exited'
        if self.store.load() != self.state:
            return 'exited'
        if self.clock() >= self.state.deadline_ns:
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


def worker(args):
    _bind_parent(args.parent_pid)
    sys.path.insert(0, str(ROOT / 'src'))
    from sonoscdplayer.hardware.displays.transition import TransitionStore
    from sonoscdplayer.hardware.displays.pins import load_display_pins
    from sonoscdplayer.hardware.inputs.event_engine import load_config
    from sonoscdplayer.ui.display_trial import run_trial
    from dataclasses import replace

    store = TransitionStore(args.state_dir)
    state = store.load()
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    if (state is None or state.phase != 'pending_confirmation' or
            state.boot_id != args.boot_id or boot_id != args.boot_id or
            state.transition_id != args.transition_id or
            state.deadline_ns != args.deadline_ns):
        raise RuntimeError('stale trial worker invocation')
    if boottime_ns() >= state.deadline_ns:
        return 11
    display = load_display_pins(args.player_config)
    if display != replace(state.candidate, adopt_boot_splash=False):
        raise RuntimeError('installed trial display configuration differs')
    interface = load_config(args.interface_config)
    # run_trial returns only after hardware cleanup. An exception, signal or
    # unrecognized status cannot produce a successful exit code.
    status = run_trial(display, interface, deadline_ns=state.deadline_ns,
                       language=args.language)
    if boottime_ns() >= state.deadline_ns:
        return 11
    return {value: code for code, value in RESULTS.items()}.get(status, 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', action='store_true', required=True)
    parser.add_argument('--parent-pid', type=int, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--boot-id', required=True)
    parser.add_argument('--transition-id', required=True)
    parser.add_argument('--deadline-ns', type=int, required=True)
    parser.add_argument('--player-config', type=Path, required=True)
    parser.add_argument('--interface-config', type=Path, required=True)
    parser.add_argument('--language', required=True)
    return worker(parser.parse_args(argv))


if __name__ == '__main__':
    raise SystemExit(main())
