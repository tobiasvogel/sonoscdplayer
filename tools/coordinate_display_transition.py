"""Coordinate cold display changes without starting services or accessing GPIO.

All adapters are trusted, bounded local operations. The caller must gate normal
services and competing installers BEFORE entering this module, keep them gated
on errors, and never interpret a returned action as a physical poweroff proof.
The systemd integration is deliberately separate.
"""
from dataclasses import dataclass
from functools import partial
import time

from tools import activate_display_transition as activation
from tools import finalize_display_transition as finalization
from tools import monitor_display_transition as monitor
from tools import rollback_display_transition as recovery
from tools import stage_display_transition as staging
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.pins import load_display_pins
from sonoscdplayer.hardware.displays.transition import TransitionError, _clock, _identifier


@dataclass(frozen=True)
class BootResult:
    action: str
    state: object
    # Conservative: a boot may have used neutral firmware even if the state
    # was committed before a coordinator restart. Never infer splash adoption.
    adopt_boot_splash: bool = False


class DisplayCoordinator:
    """Compose the existing primitives; no implicit initialization or retries."""

    def __init__(self, store, *, boot_id, player_config, boot_directory, system_root,
                 clock=monitor.boottime_ns, sleep=time.sleep):
        self.store = store
        self.boot_id = _identifier(boot_id)
        self.paths = dict(player_config=player_config, boot_directory=boot_directory,
                          system_root=system_root)
        self.clock = clock
        self.sleep = sleep

    def _check(self, state):
        if self.store.load() != state:
            raise TransitionError('stale coordinator state')

    def _check_confirmed(self, state):
        if load_display_pins(self.paths['player_config']) != state.confirmed:
            raise TransitionError('installed display differs from confirmed settings')

    def prepare(self, expected, candidate, **build_options):
        """Snapshot and build without changing live artifacts or stopping services.

        The caller has validated wiring and the full configuration. If a build
        fails, a prepared record remains; explicit cancellation is safe. Never
        synthesize an old confirmed configuration for a first installation.
        """
        with monitor.coordinator_lock(self.store):
            self._check(expected)
            if expected is None or expected.phase != 'confirmed':
                raise TransitionError('preparation requires a confirmed display')
            self._check_confirmed(expected)
            state = self.store.prepare(expected, candidate, boot_id=self.boot_id)
            backup.create_snapshot(self.store.directory, state, **self.paths)
            staging.stage_transition(self.store.directory, state, **build_options)
            return state

    def cancel(self, expected):
        """Cancel only an unarmed preparation; retain private evidence."""
        with monitor.coordinator_lock(self.store):
            self._check(expected)
            return self.store.cancel(expected)

    def arm_and_poweroff(self, expected, *, quiesce, show_swap, poweroff):
        """Use the old display only, before controlled shutdown.

        quiesce must gate competing consumers; show_swap is the exclusive old
        display writer, must release access before returning and must be bounded.
        The future service adapter must prevent normal shutdown frames from
        overwriting the instruction. Never call this method during recovery.
        """
        with monitor.coordinator_lock(self.store):
            self._check(expected)
            if (expected is None or expected.phase != 'prepared' or
                    expected.boot_id != self.boot_id):
                raise TransitionError('arming requires preparation in this boot')
            monitor._require_quiescence(quiesce)
            armed = activation.arm_for_shutdown(self.store, expected,
                                                boot_id=self.boot_id, **self.paths)
            if show_swap() is not True:
                raise TransitionError('swap instruction not presented; keep services gated')
            return monitor._shutdown(armed, poweroff, 'display_swap')

    def boot(self, *, quiesce, start_trial, poll_trial, poweroff):
        """Dispatch the persistent state; never enable normal services here.

        No state is ambiguous (first install or legacy migration). An armed
        record in its original boot is not a license to activate or try again.
        The lock handoff to monitor_trial is intentional: it independently
        checks the exact state and durably claims the single trial. Any racing
        coordinator must fail closed; services remain gated throughout.
        """
        with monitor.coordinator_lock(self.store):
            state = self.store.load()
            if state is None:
                return BootResult('initial_configuration_required', None)
            if state.phase == 'confirmed':
                self._check_confirmed(state)
                return BootResult('normal_ready', state)
            if state.phase == 'prepared':
                self._check_confirmed(state)
                return BootResult('preparation_pending', state)
            monitor._require_quiescence(quiesce)
            if state.phase == 'armed':
                if state.boot_id == self.boot_id:
                    return BootResult('armed_shutdown_required', state)
                try:
                    state = activation.activate_trial(
                        self.store, state, boot_id=self.boot_id,
                        now_ns=_clock(self.clock()), timeout_ns=monitor.TRIAL_TIMEOUT_NS,
                        **self.paths)
                except Exception:
                    current = self.store.load()
                    if (current is None or current.transition_id != state.transition_id or
                            current.phase != 'rollback_required'):
                        raise
                    state = current
        # No hardware output on the recovery path. The monitor owns its lock
        # and quiesces again before any rollback or finalization writes.
        result = monitor.monitor_trial(
            self.store, state, boot_id=self.boot_id, **self.paths,
            start_trial=start_trial, poll_trial=poll_trial, quiesce=quiesce,
            poweroff=poweroff, commit_candidate=partial(finalization.finalize_candidate, self.store),
            clock=self.clock, sleep=self.sleep)
        return BootResult(result.action, result.state)

    def finish_return(self, expected, *, physical_verified, quiesce):
        """Complete a separately verified local return, never infer from boot ID.

        The trusted adapter must have verified the original panel and stopped
        its own test process. No native return screen is requested here.
        """
        with monitor.coordinator_lock(self.store):
            self._check(expected)
            if (expected is None or expected.phase != 'restored' or
                    expected.boot_id == self.boot_id or physical_verified is not True):
                raise TransitionError('verified return in a subsequent boot required')
            monitor._require_quiescence(quiesce)
            state = recovery.finish_recovery(self.store, expected, boot_id=self.boot_id,
                                             physical_verified=True, display_quiesced=True,
                                             **self.paths)
            return BootResult('normal_ready', state)
