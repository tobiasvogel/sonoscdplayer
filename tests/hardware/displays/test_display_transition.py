"""Offline tests for durable display hardware transition state."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from threading import Barrier
from unittest.mock import patch
import uuid

import pytest

from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import (
    MAX_BYTES, STATE_FILE, TransitionError, TransitionStore,
)


BOOT_A, BOOT_B, BOOT_C = (str(uuid.UUID(int=n)) for n in (1, 2, 3))
OLD = DisplayPins()
NEW = DisplayPins(controller='ssd1351', rotation=90, color_order='bgr')
TIMEOUT = 120_000_000_000


@pytest.fixture
def store(tmp_path):
    directory = tmp_path / 'transition'
    directory.mkdir(mode=0o700)
    return TransitionStore(directory)


def armed(store):
    initial = store.initialize(OLD)
    prepared = store.prepare(initial, NEW, boot_id=BOOT_A)
    return store.arm(prepared, boot_id=BOOT_A)


def trial(store):
    return store.observe_boot(armed(store), boot_id=BOOT_B, now_ns=100,
                              timeout_ns=TIMEOUT)


def test_successful_transition_preserves_old_until_confirmed(store):
    assert store.load() is None
    state = store.initialize(OLD)
    prepared = store.prepare(state, NEW, boot_id=BOOT_A)
    assert prepared.confirmed == OLD and prepared.candidate == NEW
    assert store.load() == prepared
    state = store.arm(prepared, boot_id=BOOT_A)
    assert store.observe_boot(state, boot_id=BOOT_A, now_ns=0,
                              timeout_ns=TIMEOUT) == state
    pending = store.observe_boot(state, boot_id=BOOT_B, now_ns=100,
                                 timeout_ns=TIMEOUT)
    assert pending.phase == 'pending_confirmation'
    assert pending.confirmed == OLD and pending.candidate == NEW
    assert pending.deadline_ns == 100 + TIMEOUT
    reopened = TransitionStore(store.directory)
    assert reopened.load() == pending
    confirmed = reopened.confirm(pending, boot_id=BOOT_B, now_ns=101)
    assert confirmed.phase == 'confirmed' and confirmed.confirmed == NEW
    assert confirmed.candidate is None and confirmed.transition_id is None
    assert reopened.load() == confirmed


def test_preparation_without_arming_does_not_activate_after_new_boot(store):
    initial = store.initialize(OLD)
    prepared = store.prepare(initial, NEW, boot_id=BOOT_A)
    assert store.observe_boot(prepared, boot_id=BOOT_B, now_ns=0,
                              timeout_ns=TIMEOUT) == prepared
    with pytest.raises(TransitionError):
        store.arm(prepared, boot_id=BOOT_B)
    assert store.cancel(prepared) == initial


def test_monitor_restart_does_not_extend_deadline(store):
    pending = trial(store)
    reopened = TransitionStore(store.directory)
    assert reopened.observe_boot(pending, boot_id=BOOT_B, now_ns=1_000,
                                 timeout_ns=TIMEOUT * 2) == pending
    assert reopened.load().deadline_ns == pending.deadline_ns


def test_timeout_and_late_confirmation(store):
    pending = trial(store)
    with pytest.raises(TransitionError):
        store.confirm(pending, boot_id=BOOT_B, now_ns=pending.deadline_ns)
    rollback = store.observe_boot(pending, boot_id=BOOT_B, now_ns=pending.deadline_ns,
                                  timeout_ns=TIMEOUT)
    assert rollback.phase == 'rollback_required'
    assert rollback.confirmed == OLD and rollback.candidate == NEW
    assert rollback.deadline_ns is None
    with pytest.raises(TransitionError):
        store.confirm(rollback, boot_id=BOOT_B, now_ns=100)


def test_interrupted_trial_does_not_repeat_on_another_boot(store):
    pending = trial(store)
    rollback = store.observe_boot(pending, boot_id=BOOT_C, now_ns=1,
                                  timeout_ns=TIMEOUT)
    assert rollback.phase == 'rollback_required'
    assert store.observe_boot(rollback, boot_id=BOOT_C, now_ns=2,
                              timeout_ns=TIMEOUT) == rollback
    assert store.load().confirmed == OLD


def test_restore_retains_both_configs_until_subsequent_boot(store):
    pending = trial(store)
    rollback = store.request_rollback(pending, boot_id=BOOT_B)
    restored = store.mark_restored(rollback, boot_id=BOOT_B)
    assert restored.phase == 'restored'
    assert restored.confirmed == OLD and restored.candidate == NEW
    with pytest.raises(TransitionError):
        store.finish_restore(restored, boot_id=BOOT_B)
    state = store.finish_restore(restored, boot_id=BOOT_C)
    assert state.phase == 'confirmed' and state.confirmed == OLD
    assert state.candidate is None


def test_stale_state_cannot_override_newer_transition(store):
    initial = store.initialize(OLD)
    prepared = store.prepare(initial, NEW, boot_id=BOOT_A)
    with pytest.raises(TransitionError, match='stale'):
        store.prepare(initial, NEW, boot_id=BOOT_A)
    store.cancel(prepared)
    new_prepared = store.prepare(initial, NEW, boot_id=BOOT_A)
    assert new_prepared.transition_id != prepared.transition_id
    with pytest.raises(TransitionError, match='stale'):
        store.arm(prepared, boot_id=BOOT_A)
    assert store.load() == new_prepared


def test_illegal_operations_do_not_change_state(store):
    state = armed(store)
    for action in (lambda: store.cancel(state),
                   lambda: store.confirm(state, boot_id=BOOT_B, now_ns=0),
                   lambda: store.mark_restored(state, boot_id=BOOT_A),
                   lambda: store.prepare(state, NEW, boot_id=BOOT_A),
                   lambda: store.initialize(NEW)):
        with pytest.raises(TransitionError):
            action()
        assert store.load() == state


def test_non_hardware_change_is_not_a_cold_transition(store):
    state = store.initialize(OLD)
    with pytest.raises(TransitionError, match='hardware change'):
        store.prepare(state, replace(OLD, contrast=42), boot_id=BOOT_A)
    assert store.load() == state


def test_wrong_boot_cannot_confirm(store):
    pending = trial(store)
    with pytest.raises(TransitionError):
        store.confirm(pending, boot_id=BOOT_C, now_ns=0)
    assert store.load() == pending


@pytest.mark.parametrize('payload', [b'', b'{', b'{}', b'x' * (MAX_BYTES + 1),
                                     b'{"version":1,"version":1,"state":{}}'])
def test_corruption_never_treated_as_missing(store, payload):
    path = store.directory / STATE_FILE
    path.write_bytes(payload)
    path.chmod(0o600)
    with pytest.raises(TransitionError):
        store.load()
    with pytest.raises(TransitionError):
        store.initialize(OLD)
    assert path.read_bytes() == payload


@pytest.mark.parametrize('change', ['version', 'missing_key', 'invalid_controller', 'phase'])
def test_invalid_schema_or_config_rejected(store, change):
    store.initialize(OLD)
    path = store.directory / STATE_FILE
    document = json.loads(path.read_text())
    if change == 'version':
        document['version'] = True
    elif change == 'missing_key':
        del document['state']['confirmed']['dc_pin']
    elif change == 'invalid_controller':
        document['state']['confirmed']['controller'] = 'st7735s'
    else:
        document['state']['phase'] = 'pending_confirmation'
    path.write_text(json.dumps(document))
    with pytest.raises(TransitionError):
        store.load()


def test_private_files_and_unsafe_permissions(store):
    store.initialize(OLD)
    path = store.directory / STATE_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    assert (store.directory / 'transition.lock').stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    with pytest.raises(TransitionError, match='unsafe'):
        store.load()


def test_state_symlink_refused(store, tmp_path):
    outside = tmp_path / 'outside'
    outside.write_text('unchanged')
    (store.directory / STATE_FILE).symlink_to(outside)
    with pytest.raises(OSError):
        store.initialize(OLD)
    assert outside.read_text() == 'unchanged'


def test_failed_replace_preserves_previous_state(store):
    state = store.initialize(OLD)
    with patch('sonoscdplayer.hardware.displays.transition.os.replace',
               side_effect=OSError('simulated replacement failure')):
        with pytest.raises(OSError):
            store.prepare(state, NEW, boot_id=BOOT_A)
    assert store.load() == state
    assert not list(store.directory.glob('.transition-*'))


def test_directory_fsync_failure_is_reported_not_hidden(store):
    state = store.initialize(OLD)
    real_fsync = os.fsync
    calls = []

    def fsync(fd):
        calls.append(fd)
        if len(calls) == 2:
            raise OSError('simulated directory fsync failure')
        real_fsync(fd)

    with patch('sonoscdplayer.hardware.displays.transition.os.fsync', side_effect=fsync):
        with pytest.raises(OSError):
            store.prepare(state, NEW, boot_id=BOOT_A)
    assert len(calls) == 2
    # Replacement may already have happened: callers must re-read and stop.
    assert store.load().phase == 'prepared'
    assert store.load().confirmed == OLD


def test_concurrent_confirmation_and_rollback_have_one_winner(store):
    pending = trial(store)
    barrier = Barrier(2)

    def attempt(action):
        barrier.wait(timeout=5)
        try:
            return action()
        except TransitionError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        confirm = pool.submit(attempt, lambda: store.confirm(
            pending, boot_id=BOOT_B, now_ns=101))
        rollback = pool.submit(attempt, lambda: store.request_rollback(
            pending, boot_id=BOOT_B))
        winners = [state for state in (confirm.result(), rollback.result())
                   if state is not None]
    assert len(winners) == 1
    assert store.load() == winners[0]


def test_nonprivate_directory_refused(store):
    store.directory.chmod(0o755)
    with pytest.raises(TransitionError, match='unsafe'):
        store.initialize(OLD)
    assert not (store.directory / STATE_FILE).exists()
