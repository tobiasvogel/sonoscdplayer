"""Final publication and interrupted publication recovery on an isolated FS."""
from functools import partial
import shutil
import uuid

import pytest

from test_display_transition_activation import prepared, arm, trial  # noqa: F401
from test_display_transition_monitor import LocalTrial, activate, run, assert_restored
from tools import finalize_display_transition as finalization
from tools import rollback_display_transition as recovery
from tools import monitor_display_transition as monitor
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.pins import load_display_pins
from sonoscdplayer.hardware.displays.transition import TransitionError


def finalize(prepared, state, *, clock=lambda: 100, boot_id=None):
    store, _, paths, *_ = prepared
    with monitor.coordinator_lock(store):
        return finalization.finalize_candidate(store, state, boot_id=boot_id or state.boot_id,
                                               clock=clock, **paths)


def restore(prepared, pending):
    store, _, paths, *_ = prepared
    boot_id = str(uuid.uuid4())
    state = store.request_rollback(pending, boot_id=boot_id)
    return recovery.restore_for_shutdown(store, state, boot_id=boot_id,
                                         display_quiesced=True, **paths)


def assert_original(prepared):
    store, original, paths, saved, stage, renderer, hook, script = prepared
    assert store.load().phase == 'restored'
    assert load_display_pins(paths['player_config']) == original.confirmed
    assert (paths['boot_directory'] / 'display.bin').read_bytes() == b'old splash'
    assert b'splash_screen=' not in (paths['boot_directory'] / 'config.txt').read_bytes()
    assert all(p.stat().st_mode & 0o111 == 0 for p in (renderer, hook, script))


def test_monitor_pass_publishes_final_files_before_state_commit(prepared, monkeypatch):
    store, original, paths, saved, stage, renderer, hook, script = prepared
    pending = activate(prepared)
    local = LocalTrial(pending, ['passed'])
    original_confirm = store.confirm
    def checked_confirm(state, **kwargs):
        assert store.load() == pending
        assert paths['player_config'].read_bytes() == (stage / 'player.toml').read_bytes()
        assert (paths['boot_directory'] / 'config.txt').read_bytes() == (stage / 'boot-config.txt').read_bytes()
        assert (paths['boot_directory'] / 'display.bin').read_bytes() == (stage / 'boot-display.bin').read_bytes()
        assert load_display_pins(paths['player_config']) == pending.candidate
        assert (store.directory / ('finalizing-' + pending.transition_id)).is_file()
        return original_confirm(state, **kwargs)
    monkeypatch.setattr(store, 'confirm', checked_confirm)
    result = run(prepared, pending, local,
                 commit_candidate=partial(finalization.finalize_candidate, store))
    assert result.action == 'confirmed' and store.load().confirmed == pending.candidate
    assert local.events == ['start', 'poll', 'quiesce']
    assert saved.is_dir() and stage.is_dir()
    assert renderer.read_bytes() == (stage / 'shutdown-display').read_bytes()
    assert hook.read_bytes() == (stage / ('hook-' + hook.name)).read_bytes()
    assert script.read_bytes() == (saved / ('hook-' + script.name)).read_bytes()


@pytest.mark.parametrize('failure_after', [0, 1, 2, 3])
def test_interrupted_publication_recovered_without_staging(prepared, monkeypatch, failure_after):
    pending = activate(prepared)
    calls = 0
    install = recovery._install
    class PowerLoss(BaseException):
        pass
    def interrupted(*args):
        nonlocal calls
        if calls == failure_after:
            raise PowerLoss()
        install(*args)
        calls += 1
        if calls == failure_after:
            raise PowerLoss()
    with monkeypatch.context() as m:
        m.setattr(recovery, '_install', interrupted)
        with pytest.raises(PowerLoss):
            finalize(prepared, pending)
    assert prepared[0].load() == pending
    shutil.rmtree(prepared[4])
    assert restore(prepared, pending).phase == 'restored'
    assert_original(prepared)


def test_expiry_after_last_write_rolls_back_via_monitor(prepared, monkeypatch):
    pending = activate(prepared)
    local = LocalTrial(pending, ['passed'])
    install = recovery._install
    def expire(path, *args):
        install(path, *args)
        if path.name == 'config.txt' and path.read_bytes() == b'candidate firmware\n':
            local.now = pending.deadline_ns
    monkeypatch.setattr(recovery, '_install', expire)
    result = run(prepared, pending, local,
                 commit_candidate=partial(finalization.finalize_candidate, prepared[0]))
    assert_restored(prepared, result, local)
    assert_original(prepared)


@pytest.mark.parametrize('reason', ['expired', 'wrong_boot', 'changed_runtime', 'damaged_stage'])
def test_preflight_failure_does_not_publish(prepared, reason):
    pending = activate(prepared)
    store, _, paths, _, stage, *_ = prepared
    clock = lambda: pending.deadline_ns if reason == 'expired' else 100
    boot_id = str(uuid.uuid4()) if reason == 'wrong_boot' else pending.boot_id
    if reason == 'changed_runtime':
        with paths['player_config'].open('a') as stream:
            stream.write('# manual edit\n')
    if reason == 'damaged_stage':
        (stage / 'boot-display.bin').write_bytes(b'corrupt')
    before = (paths['boot_directory'] / 'config.txt').read_bytes()
    with pytest.raises(TransitionError):
        finalize(prepared, pending, clock=clock, boot_id=boot_id)
    assert store.load() == pending
    assert (paths['boot_directory'] / 'config.txt').read_bytes() == before
    assert not (store.directory / ('finalizing-' + pending.transition_id)).exists()


@pytest.mark.parametrize('damage', ['manual_firmware', 'journal'])
def test_unrecognized_firmware_still_requires_manual_recovery(prepared, monkeypatch, damage):
    pending = activate(prepared)
    store, _, paths, *_ = prepared
    def refuse(*args, **kwargs):
        raise OSError('simulated final state write failure')
    with monkeypatch.context() as m:
        m.setattr(store, 'confirm', refuse)
        with pytest.raises(OSError):
            finalize(prepared, pending)
    if damage == 'manual_firmware':
        (paths['boot_directory'] / 'config.txt').write_text('manual change\n')
    else:
        (store.directory / ('finalizing-' + pending.transition_id)).write_text('{}')
    with pytest.raises(TransitionError, match='manual recovery'):
        restore(prepared, pending)
    assert store.load().phase == 'rollback_required'


def test_finalizer_cannot_repeat_interrupted_publication(prepared, monkeypatch):
    pending = activate(prepared)
    store = prepared[0]
    install = recovery._install
    def fail(*args):
        raise OSError('before publication')
    with monkeypatch.context() as m:
        m.setattr(recovery, '_install', fail)
        with pytest.raises(OSError):
            finalize(prepared, pending)
    with pytest.raises(FileExistsError):
        finalize(prepared, pending)
    assert store.load() == pending
    assert restore(prepared, pending).phase == 'restored'


def test_commit_write_failure_before_state_replacement_recovers(prepared, monkeypatch):
    pending = activate(prepared)
    store = prepared[0]
    local = LocalTrial(pending, ['passed'])
    def fail(*args, **kwargs):
        raise OSError('state publication failed')
    monkeypatch.setattr(store, 'confirm', fail)
    result = run(prepared, pending, local,
                 commit_candidate=partial(finalization.finalize_candidate, store))
    assert_restored(prepared, result, local)
    assert_original(prepared)


@pytest.mark.parametrize('interrupt', [False, True])
def test_legacy_splash_migration_and_recovery(prepared, monkeypatch, interrupt):
    from test_display_transition_stage import Builders
    store, original, paths, saved, stage, *artifacts = prepared
    boot = paths['boot_directory']
    shutil.rmtree(saved)
    shutil.rmtree(stage)
    (boot / 'display.bin').rename(boot / 'ssd1327.bin')
    config = boot / 'config.txt'
    config.write_text(config.read_text().replace('display.bin', 'ssd1327.bin'))
    backup.create_snapshot(store.directory, original, **paths)
    finalization.activation.staging.stage_transition(
        store.directory, original, splash_assembler=store.directory.parent / 'assembler.py',
        run=Builders())
    pending = activate(prepared)
    assert not (boot / 'display.bin').exists()
    if interrupt:
        def fail(*args, **kwargs):
            raise OSError('before state commit')
        with monkeypatch.context() as m:
            m.setattr(store, 'confirm', fail)
            with pytest.raises(OSError):
                finalize(prepared, pending)
        assert (boot / 'display.bin').exists() and not (boot / 'ssd1327.bin').exists()
        shutil.rmtree(stage)
        assert restore(prepared, pending).phase == 'restored'
        assert not (boot / 'display.bin').exists()
        assert (boot / 'ssd1327.bin').read_bytes() == b'old splash'
    else:
        assert finalize(prepared, pending).confirmed == pending.candidate
        assert (boot / 'display.bin').read_bytes() == b'new splash'
        assert not (boot / 'ssd1327.bin').exists()


def test_journal_sync_failure_prevents_live_writes(prepared, monkeypatch):
    pending = activate(prepared)
    store, _, paths, *_ = prepared
    boot = paths['boot_directory']
    before = [p.read_bytes() for p in (boot / 'config.txt', boot / 'display.bin', paths['player_config'])]
    sync = backup._sync_directory
    def fail(path):
        if path == store.directory:
            raise OSError('journal directory sync failed')
        return sync(path)
    with monkeypatch.context() as m:
        m.setattr(backup, '_sync_directory', fail)
        with pytest.raises(OSError):
            finalize(prepared, pending)
    assert store.load() == pending
    assert before == [p.read_bytes() for p in (boot / 'config.txt', boot / 'display.bin', paths['player_config'])]
    assert restore(prepared, pending).phase == 'restored'


def test_ambiguous_commit_failure_does_not_undo_confirmed_state(prepared, monkeypatch):
    pending = activate(prepared)
    store = prepared[0]
    local = LocalTrial(pending, ['passed'])
    confirm = store.confirm
    def ambiguous(*args, **kwargs):
        confirm(*args, **kwargs)
        raise OSError('simulated error after state replacement')
    monkeypatch.setattr(store, 'confirm', ambiguous)
    with pytest.raises(OSError):
        run(prepared, pending, local,
            commit_candidate=partial(finalization.finalize_candidate, store))
    assert store.load().confirmed == pending.candidate
    assert store.load().phase == 'confirmed'
    assert 'poweroff' not in local.events
