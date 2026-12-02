"""Rollback recovery with isolated files; never issues a shutdown."""
from dataclasses import replace
import shutil
import tomllib
import uuid

import pytest

from test_display_transition_activation import prepared, arm, trial  # noqa: F401
from tools import rollback_display_transition as recovery
from sonoscdplayer.hardware.displays.pins import load_display_pins
from sonoscdplayer.hardware.displays.transition import TransitionError
from sonoscdplayer.hardware.displays import transition_backup as backup


def fail_trial(prepared):
    store, _, paths, *_ = prepared
    pending = trial(prepared, arm(prepared))
    return store.request_rollback(pending, boot_id=pending.boot_id)


def restore(prepared, state, **overrides):
    store, _, paths, *_ = prepared
    return recovery.restore_for_shutdown(store, state, **(dict(
        boot_id=state.boot_id, display_quiesced=True, **paths) | overrides))


def finish(prepared, state, **overrides):
    store, _, paths, *_ = prepared
    return recovery.finish_recovery(store, state, **(dict(
        boot_id=str(uuid.uuid4()), physical_verified=True,
        display_quiesced=True, **paths) | overrides))


def test_full_rollback_neutral_until_verified_return(prepared):
    store, original, paths, saved, stage, renderer, hook, script = prepared
    state = fail_trial(prepared)
    restored = restore(prepared, state)
    assert restored.phase == 'restored' and store.load() == restored
    assert load_display_pins(paths['player_config']) == original.confirmed
    assert paths['player_config'].read_bytes() == (saved / 'player.toml').read_bytes()
    assert b'splash_screen=' not in (paths['boot_directory'] / 'config.txt').read_bytes()
    for path, name in ((renderer, 'shutdown-display'), (hook, 'hook-' + hook.name),
                       (script, 'hook-' + script.name)):
        assert path.read_bytes() == (saved / name).read_bytes()
        assert path.stat().st_mode & 0o777 == 0o644
    assert (paths['boot_directory'] / 'display.bin').read_bytes() == b'old splash'
    final = finish(prepared, restored)
    assert final.phase == 'confirmed' and final.confirmed == original.confirmed
    assert (paths['boot_directory'] / 'config.txt').read_bytes() == (saved / 'boot-config.txt').read_bytes()
    assert all(p.stat().st_mode & 0o777 == 0o755 for p in (renderer, hook, script))
    assert store.load() == final and saved.is_dir() and stage.is_dir()


@pytest.mark.parametrize('missing', [False, True])
def test_recovery_does_not_depend_on_staging(prepared, missing):
    state = fail_trial(prepared)
    stage = prepared[4]
    if missing:
        shutil.rmtree(stage)
    else:
        (stage / 'player.toml').write_text('corrupted')
    assert restore(prepared, state).phase == 'restored'


def test_unrelated_player_edits_preserved(prepared):
    state = fail_trial(prepared)
    player = prepared[2]['player_config']
    player.write_text(player.read_text().replace('max_buffer_mib = 32', 'max_buffer_mib = 64')
                      + '\n[sonos]\nuse_queue = false\n# new comment\n')
    restored = restore(prepared, state)
    final = finish(prepared, restored)
    data = tomllib.loads(player.read_text())
    assert data['streaming']['max_buffer_mib'] == 64
    assert data['sonos']['use_queue'] is False
    assert '# new comment' in player.read_text()
    assert data['display'] == {'controller': 'ssd1327'}
    assert load_display_pins(player) == final.confirmed


def test_wrong_phase_refused(prepared):
    with pytest.raises(TransitionError, match='quiesced'):
        restore(prepared, prepared[1])


def test_quiescence_and_boot_required(prepared):
    state = fail_trial(prepared)
    with pytest.raises(TransitionError, match='quiesced'):
        restore(prepared, state, display_quiesced=False)
    with pytest.raises(TransitionError, match='recovery boot'):
        restore(prepared, state, boot_id=str(uuid.uuid4()))
    assert prepared[0].load() == state


@pytest.mark.parametrize('overrides', [{'physical_verified': False}, {'display_quiesced': False}])
def test_return_requires_verification(prepared, overrides):
    restored = restore(prepared, fail_trial(prepared))
    with pytest.raises(TransitionError, match='verified return'):
        finish(prepared, restored, **overrides)
    assert prepared[0].load() == restored
    assert not prepared[6].stat().st_mode & 0o111


def test_return_requires_later_boot(prepared):
    restored = restore(prepared, fail_trial(prepared))
    with pytest.raises(TransitionError, match='subsequent boot'):
        finish(prepared, restored, boot_id=restored.boot_id)


def test_corrupt_backup_fails_before_any_changes(prepared):
    state = fail_trial(prepared)
    store, _, paths, saved, _, renderer, hook, script = prepared
    (saved / 'shutdown-display').write_bytes(b'damaged')
    current = {p: p.read_bytes() for p in (paths['player_config'], renderer, hook, script)}
    with pytest.raises(TransitionError, match='checksum'):
        restore(prepared, state)
    assert {p: p.read_bytes() for p in current} == current
    assert store.load() == state


def test_manual_firmware_edit_refused_before_writes(prepared):
    state = fail_trial(prepared)
    config = prepared[2]['boot_directory'] / 'config.txt'
    config.write_text(config.read_text() + 'dtparam=i2c_arm=on\n')
    with pytest.raises(TransitionError, match='firmware config changed'):
        restore(prepared, state)
    assert prepared[6].stat().st_mode & 0o111


def test_invalid_player_config_refused_before_writes(prepared):
    state = fail_trial(prepared)
    prepared[2]['player_config'].write_text('not valid TOML')
    with pytest.raises(TransitionError, match='invalid player TOML'):
        restore(prepared, state)
    assert prepared[6].stat().st_mode & 0o111


def test_unexpected_hook_refused(prepared):
    state = fail_trial(prepared)
    extra = prepared[6].parent / 'sonoscdplayer-extra'
    extra.write_bytes(b'foreign')
    with pytest.raises(TransitionError, match='unexpected installed shutdown hook'):
        restore(prepared, state)
    assert extra.read_bytes() == b'foreign'


def test_missing_original_hook_restored_and_disabled(prepared):
    state = fail_trial(prepared)
    hook = prepared[6]
    hook.unlink()
    restore(prepared, state)
    assert hook.read_bytes() == (prepared[3] / ('hook-' + hook.name)).read_bytes()
    assert not hook.stat().st_mode & 0o111


def test_originally_absent_legacy_splash_removed(prepared):
    state = fail_trial(prepared)
    legacy = prepared[2]['boot_directory'] / 'ssd1327.bin'
    legacy.write_bytes(b'added during trial')
    restore(prepared, state)
    assert not legacy.exists()


def test_symlink_destination_refused(prepared):
    state = fail_trial(prepared)
    hook = prepared[6]
    hook.unlink()
    hook.symlink_to(prepared[7])
    with pytest.raises(OSError):
        restore(prepared, state)
    assert hook.is_symlink()


def test_partial_restore_can_resume_without_restarting_trial(prepared, monkeypatch):
    state = fail_trial(prepared)
    original = recovery._install
    count = 0

    def interrupted(*args):
        nonlocal count
        count += 1
        if count == 3:
            raise OSError('simulated storage failure')
        return original(*args)

    monkeypatch.setattr(recovery, '_install', interrupted)
    with pytest.raises(OSError, match='storage failure'):
        restore(prepared, state)
    assert prepared[0].load() == state
    monkeypatch.setattr(recovery, '_install', original)
    restored = restore(prepared, state)
    assert restored.phase == 'restored'
    assert not prepared[6].stat().st_mode & 0o111


def test_rollback_after_incomplete_arming(prepared):
    store, state, paths, *_ = prepared
    armed = store.arm(state, boot_id=state.boot_id)
    failed = store.request_rollback(armed, boot_id=armed.boot_id)
    restored = restore(prepared, failed)
    assert restored.phase == 'restored'
    assert b'splash_screen=' not in (paths['boot_directory'] / 'config.txt').read_bytes()


def test_adopt_boot_splash_temporarily_disabled_for_old_display(prepared):
    # Exercise the TOML transformation independently with a confirmed splash.
    state = fail_trial(prepared)
    state = replace(state, confirmed=replace(state.confirmed, adopt_boot_splash=True))
    original = b'[display]\ncontroller = "ssd1327"\nadopt_boot_splash = true\n'
    candidate = b'[display]\ncontroller = "ssd1351"\nadopt_boot_splash = false\n'
    neutral = recovery._player_payload(original, candidate, state, neutral=True)
    assert tomllib.loads(neutral.decode())['display']['adopt_boot_splash'] is False
    restored = recovery._player_payload(original, neutral, state, neutral=False)
    assert restored == original


def test_stale_state_refused(prepared):
    state = fail_trial(prepared)
    prepared[0].request_rollback(state, boot_id=str(uuid.uuid4()))
    with pytest.raises(TransitionError, match='stale'):
        restore(prepared, state)


def test_led_pin_changes_are_not_treated_as_unrelated_settings(prepared):
    state = fail_trial(prepared)
    player = prepared[2]['player_config']
    player.write_text(player.read_text() + '\n[led_outputs]\npower_pin = 13\nconnection_pin = 12\n')
    with pytest.raises(TransitionError, match='LED pin assignments changed'):
        restore(prepared, state)
    assert prepared[0].load() == state
    assert prepared[6].stat().st_mode & 0o111


def test_interrupted_return_completion_can_resume(prepared, monkeypatch):
    restored = restore(prepared, fail_trial(prepared))
    original = recovery._install

    def interrupted(path, *args):
        if path.name == 'config.txt':
            raise OSError('simulated firmware write failure')
        return original(path, *args)

    monkeypatch.setattr(recovery, '_install', interrupted)
    boot_id = str(uuid.uuid4())
    with pytest.raises(OSError, match='firmware write failure'):
        finish(prepared, restored, boot_id=boot_id)
    assert prepared[0].load() == restored
    assert b'splash_screen=' not in (prepared[2]['boot_directory'] / 'config.txt').read_bytes()
    monkeypatch.setattr(recovery, '_install', original)
    assert finish(prepared, restored, boot_id=boot_id).phase == 'confirmed'
