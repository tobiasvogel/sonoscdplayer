"""Independent display trial supervision, without GPIO or systemd integration.

The future privileged service must gate normal services before invoking this
module. All privileged transition/install operations must use coordinator_lock
(or run under its owner's control). Callbacks are trusted local adapters,
not web/RPC commands. They must be bounded and must not re-acquire the lock.
A service supervisor must restart this monitor if it dies; the durable claim
then prevents a second trial. This is not a watchdog for a hung OS or callback.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import logging
import os
import time

from tools import activate_display_transition as activation
from tools import rollback_display_transition as recovery
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.transition import (
    TransitionError, TransitionState, TransitionStore, _clock, _identifier,
)

POLL_NS = 100_000_000
TRIAL_TIMEOUT_NS = 120_000_000_000


@contextmanager
def coordinator_lock(store):
    """Exclusive, nonblocking ownership of external transition operations.

    Separate from TransitionStore's short-lived state lock. Never unlink the
    lock file: competing processes must always lock the same inode.
    """
    directory = os.open(store.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        TransitionStore._private(directory, directory=True)
        fd = os.open('coordinator.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW |
                     os.O_NONBLOCK, 0o600, dir_fd=directory)
        try:
            TransitionStore._private(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise TransitionError('display transition coordinator already running') from exc
            yield
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def boottime_ns():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


@dataclass(frozen=True)
class MonitorResult:
    action: str
    state: TransitionState
    reason: str


def _require_quiescence(quiesce):
    if quiesce() is not True:
        raise TransitionError('display and player consumers could not be quiesced')


def _shutdown(state, poweroff, reason):
    if poweroff() is not True:
        raise TransitionError('recovery poweroff was not accepted')
    return MonitorResult('poweroff_requested', state, reason)


def _rollback(store, state, *, boot_id, paths, quiesce, poweroff, reason):
    # Fail closed on a stale state instead of undoing somebody else's commit.
    if store.load() != state:
        raise TransitionError('display transition changed during supervision')
    pending = store.request_rollback(state, boot_id=boot_id)
    _require_quiescence(quiesce)
    restored = recovery.restore_for_shutdown(
        store, pending, boot_id=boot_id, display_quiesced=True, **paths)
    return _shutdown(restored, poweroff, reason)


def monitor_trial(store, state, *, boot_id, player_config, boot_directory,
                  system_root, start_trial, poll_trial, quiesce, poweroff,
                  commit_candidate=None, clock=boottime_ns, sleep=time.sleep):
    """Supervise one activated trial, or resume recovery, under exclusive lock.

    start_trial() starts the isolated local UI and returns exactly True on
    success. poll_trial() is a nonblocking, trusted process/result check:
    pending, passed (both tasks), failed, timed_out, or exited. An unexpected
    value or exception is a failure. The adapter must reject stale results,
    bind them to this transition and boot, and check process liveness.

    quiesce() stops/gates ALL display/player consumers (including shutdown
    services) and returns exactly True only when safe. poweroff() requests
    poweroff, never reboot, and returns exactly True if accepted. Neither is
    supplied by this patch; normal services must remain gated on any exception.

    commit_candidate(state, *, boot_id, clock, **paths) is reserved for the
    future transactional finalizer. It must durably publish all final assets,
    check the original deadline at the commit point, then commit the state as
    its LAST operation. If absent, a passed test fails closed into recovery.
    This monitor never calls TransitionStore.confirm itself. The finalizer
    runs under the same coordinator lock and must not acquire it again.

    Activation is performed separately before this function. An armed state
    in a different boot here denotes incomplete activation, not a new trial.
    A restored state in a subsequent boot requires local return verification.
    No callback may enable normal operation or start a second test attempt.
    """
    _identifier(boot_id)
    paths = dict(player_config=player_config, boot_directory=boot_directory,
                 system_root=system_root)
    with coordinator_lock(store):
        if not isinstance(state, TransitionState) or store.load() != state:
            raise TransitionError('stale or missing display transition state')
        if state.phase == 'restored':
            if state.boot_id != boot_id:
                return MonitorResult('return_verification_required', state, 'restored')
            _require_quiescence(quiesce)
            return _shutdown(state, poweroff, 'restored')
        if state.phase == 'rollback_required':
            return _rollback(store, state, boot_id=boot_id, paths=paths,
                             quiesce=quiesce, poweroff=poweroff, reason='resume_rollback')
        if state.phase == 'armed' and state.boot_id != boot_id:
            return _rollback(store, state, boot_id=boot_id, paths=paths,
                             quiesce=quiesce, poweroff=poweroff, reason='incomplete_activation')
        if state.phase != 'pending_confirmation':
            raise TransitionError('monitor requires an activated trial or recovery')

        reason = 'trial_error'
        try:
            if state.boot_id != boot_id:
                reason = 'interrupted_boot'
            elif _clock(clock()) >= state.deadline_ns:
                reason = 'timed_out'
            else:
                claim = store.directory / ('monitor-started-' + state.transition_id)
                if backup._exists(claim):
                    reason = 'interrupted_monitor'
                else:
                    activation.verify_trial_ready(store, state, boot_id=boot_id,
                                                  now_ns=_clock(clock()), **paths)
                    # Durable claim BEFORE starting the UI. Presence alone is
                    # sufficient to deny a retry, even if the file is damaged.
                    backup._write_file(claim, (boot_id + '\n').encode('ascii'))
                    backup._sync_directory(store.directory)
                    if _clock(clock()) >= state.deadline_ns:
                        reason = 'timed_out'
                    elif start_trial() is not True:
                        reason = 'start_failed'
                    else:
                        while True:
                            now = _clock(clock())
                            if now >= state.deadline_ns:
                                reason = 'timed_out'
                                break
                            if store.load() != state:
                                raise TransitionError('display transition changed during supervision')
                            status = poll_trial()
                            # A late result must not win over expiry during poll.
                            now = _clock(clock())
                            if now >= state.deadline_ns:
                                reason = 'timed_out'
                                break
                            if status == 'pending':
                                sleep(min(POLL_NS, state.deadline_ns - now) / 1_000_000_000)
                                continue
                            if status != 'passed':
                                reason = status if status in ('failed', 'timed_out', 'exited') else 'invalid_result'
                                break
                            if commit_candidate is None:
                                reason = 'finalizer_unavailable'
                                break
                            _require_quiescence(quiesce)
                            now = _clock(clock())
                            if now >= state.deadline_ns:
                                reason = 'timed_out'
                                break
                            activation.verify_trial_ready(store, state, boot_id=boot_id,
                                                          now_ns=now, **paths)
                            commit_candidate(state, boot_id=boot_id, clock=clock, **paths)
                            final = store.load()
                            if final != TransitionState('confirmed', state.candidate):
                                raise TransitionError('finalizer did not commit the candidate')
                            return MonitorResult('confirmed', final, 'passed')
        except Exception:
            # The state may have changed if a durable write failed after
            # replacement. Do not guess or overwrite a committed configuration.
            current = store.load()
            if current != state:
                raise
            logging.getLogger(__name__).exception('Display trial supervision failed')
            reason = 'trial_error'
        return _rollback(store, state, boot_id=boot_id, paths=paths,
                         quiesce=quiesce, poweroff=poweroff, reason=reason)
