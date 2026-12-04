"""Publish a verified candidate after the local visual trial.

The caller owns coordinator_lock, has verified both local tasks and has
quiesced/gated all consumers. No service or hardware access occurs here.
Keep the backup and finalization record until recovery is no longer needed.
"""
from __future__ import annotations

import json
from pathlib import Path

from tools import activate_display_transition as activation
from tools import rollback_display_transition as recovery
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.transition import TransitionError, _clock


def finalize_candidate(store, state, *, boot_id, clock, player_config,
                       boot_directory, system_root):
    """Monitor callback: publish final artifacts, then commit state last.

    No second attempt is allowed. A failure before the state commit leaves
    the pending transition recoverable from its original snapshot. The
    monitor must initiate rollback and keep consumers gated on exceptions.
    """
    paths = dict(player_config=player_config, boot_directory=boot_directory,
                 system_root=system_root)

    def check_window():
        if store.load() != state:
            raise TransitionError('display transition changed during finalization')
        now = _clock(clock())
        if (state.phase != 'pending_confirmation' or state.boot_id != boot_id or
                now >= state.deadline_ns):
            raise TransitionError('no valid finalization window')
        return now

    activation.verify_trial_ready(store, state, boot_id=boot_id,
                                  now_ns=check_window(), **paths)
    entries, staged, sources, snapshot, stage, neutral = activation._verified(
        store, state, **paths)
    expected, _ = activation._runtime_plan(entries, staged, stage, snapshot, state)
    expected['boot-config.txt'] = recovery._metadata(entries['boot-config.txt'], neutral)
    activation._check_live(expected, sources)
    original_manifest = backup.verify_snapshot(store.directory, state)
    stage_manifest = activation.staging.verify_stage(store.directory, state)
    plan = []

    def staged_bytes(name):
        data = activation._read_private(stage / name)
        if staged[name] != {'sha256': activation._digest(data), 'size': len(data)}:
            raise TransitionError('staged artifact changed during finalization')
        return data

    def add(name, data, metadata):
        target = recovery._metadata(metadata, data) if metadata is not None else None
        plan.append((sources[name][0], data, target, expected[name]))
        expected[name] = target

    # Publish splash bytes before config.txt can refer to them. A legacy
    # splash supplies metadata if display.bin did not previously exist.
    if 'boot-display.bin' in staged:
        metadata = entries['boot-display.bin'] or entries['boot-ssd1327.bin']
        if metadata is None:
            raise TransitionError('no original splash metadata')
        add('boot-display.bin', staged_bytes('boot-display.bin'), metadata)
    # Keep any legacy file until config.txt no longer refers to it.
    add('player.toml', staged_bytes('player.toml'), entries['player.toml'])
    firmware = staged_bytes('boot-config.txt')
    add('boot-config.txt', firmware, entries['boot-config.txt'])
    if entries['boot-ssd1327.bin'] is not None and 'boot-display.bin' in staged:
        add('boot-ssd1327.bin', None, None)

    # Persist authorization for exactly these firmware bytes BEFORE writing
    # any installed file. Recovery must not depend on a surviving stage.
    record = recovery._finalization_record(state, original_manifest, firmware)
    journal = Path(store.directory) / ('finalizing-' + state.transition_id)
    check_window()
    backup._write_file(journal, (json.dumps(record, sort_keys=True) + '\n').encode())
    backup._sync_directory(store.directory)
    if not recovery._authorized_final_firmware(store, state, original_manifest, firmware):
        raise TransitionError('finalization record could not be verified')
    for operation in plan:
        check_window()
        recovery._install(*operation)
    if (backup.verify_snapshot(store.directory, state) != original_manifest or
            activation.staging.verify_stage(store.directory, state) != stage_manifest):
        raise TransitionError('snapshot or staging changed during finalization')
    if backup._sources(Path(player_config), Path(boot_directory), Path(system_root)) != sources:
        raise TransitionError('installed artifact set changed during finalization')
    activation._check_live(expected, sources)
    # _install syncs each changed file and its directory. No normal services
    # may start before the durable state commit succeeds.
    return store.confirm(state, boot_id=boot_id, now_ns=check_window())
