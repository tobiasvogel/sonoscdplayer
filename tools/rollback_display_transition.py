"""Recover a failed display trial from its verified original snapshot.

No CLI or service hooks. The privileged coordinator MUST serialize all
installation changes and stop/gate all display consumers before calling these
functions. It must keep them gated on error, and request poweroff (not reboot)
after restore_for_shutdown. This module does not verify physical rewiring.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import tomllib

from tools import activate_display_transition as activation
from tools.configure import replace_values
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionError, _identifier


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _document(data):
    try:
        return tomllib.loads(data.decode('utf-8'))
    except (ValueError, UnicodeError) as exc:
        raise TransitionError('cannot preserve unrelated settings in invalid player TOML') from exc


def _player_payload(original, current, state, *, neutral):
    """Restore the display table without discarding unrelated live TOML edits."""
    old = _document(original)
    live = _document(current)
    # Early firmware LED levels also depend on player.toml. Unlike audio
    # or Sonos settings, changed LED assignments are not unrelated edits.
    def led_pins(document):
        leds = document.get('led_outputs', {})
        if not isinstance(leds, dict):
            raise TransitionError('invalid LED configuration during recovery')
        return (leds.get('power_pin', 12), leds.get('connection_pin', 13))

    if led_pins(old) != led_pins(live):
        raise TransitionError('LED pin assignments changed; manual recovery required')
    target = dict(old.get('display', {}))
    if neutral and state.confirmed.adopt_boot_splash:
        target['adopt_boot_splash'] = False
    if not isinstance(live.get('display', {}), dict):
        raise TransitionError('invalid live display table')
    expected = dict(live)
    if 'display' in old or target or 'display' in live:
        expected['display'] = target
    # Exact old bytes when the only changes were made by our activation.
    candidate = activation.staging._candidate_config(original.decode('utf-8'), state)
    trial = replace(state, candidate=replace(state.candidate, adopt_boot_splash=False))
    trial_bytes = activation.staging._candidate_config(original.decode('utf-8'), trial)
    old_neutral = replace_values(original.decode('utf-8'), {
        ('display', 'adopt_boot_splash'): False}).encode('utf-8') if state.confirmed.adopt_boot_splash else original
    if current in (original, old_neutral, candidate, trial_bytes):
        result = old_neutral if neutral else original
        expected = dict(old)
        if 'display' in old or target:
            expected['display'] = target
    else:
        edits = {('display', key): target.get(key)
                 for key in set(live.get('display', {})) | set(target)}
        result = replace_values(current.decode('utf-8'), edits).encode('utf-8')
    parsed = _document(result)
    wanted = replace(state.confirmed, adopt_boot_splash=False) if neutral else state.confirmed
    if parsed != expected or DisplayPins(**parsed.get('display', {})) != wanted:
        raise TransitionError('rollback TOML would change unrelated or confirmed settings')
    service = parsed.get('service', {})
    if not isinstance(service, dict) or service.get('experimental_safe_screen', False) is not False:
        raise TransitionError('experimental exitrd must remain disabled')
    return result


def _metadata(record, data, *, disabled=False):
    return record | {'sha256': _digest(data), 'size': len(data),
                     'mode': record['mode'] & ~0o111 if disabled else record['mode']}


def _install(path, data, expected, current):
    """Replace/create/delete one known artifact; no multi-file atomicity."""
    if backup._record(path, False)[1] != current:
        raise TransitionError('rollback destination changed before publication')
    if expected == current:
        return
    if expected is None:
        path.unlink()
        backup._sync_directory(path.parent)
    else:
        if expected['mode'] & ~0o777:
            raise TransitionError('unsupported rollback artifact permissions')
        fd, name = tempfile.mkstemp(prefix='.display-rollback-', dir=path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                info = os.fstat(stream.fileno())
                if (info.st_uid, info.st_gid) != (expected['uid'], expected['gid']):
                    os.fchown(stream.fileno(), expected['uid'], expected['gid'])
                if stat.S_IMODE(info.st_mode) != expected['mode']:
                    os.fchmod(stream.fileno(), expected['mode'])
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if backup._record(path, False)[1] != current:
                raise TransitionError('rollback destination changed before replacement')
            os.replace(name, path)
            backup._sync_directory(path.parent)
        finally:
            Path(name).unlink(missing_ok=True)
    if backup._record(path, False)[1] != expected:
        raise TransitionError('rollback artifact verification failed')


def _finalization_record(state, manifest, firmware):
    """Bind an authorized firmware replacement to this original snapshot."""
    return {'version': 1, 'transition_id': state.transition_id,
            'original_sha256': manifest['files']['boot-config.txt']['sha256'],
            'firmware_sha256': _digest(firmware), 'firmware_size': len(firmware)}


def _authorized_final_firmware(store, state, manifest, data):
    if data is None:
        return False
    journal = store.directory / ('finalizing-' + state.transition_id)
    try:
        raw, _ = backup._read_file(journal, backup.MAX_MANIFEST_BYTES, private=True)
    except (OSError, ValueError):
        return False
    expected = _finalization_record(state, manifest, data)
    # Require canonical bytes, not just Python's permissive numeric equality.
    return raw == (json.dumps(expected, sort_keys=True) + '\n').encode()


def _plan(store, state, *, player_config, boot_directory, system_root, neutral):
    if store.load() != state:
        raise TransitionError('stale display transition state')
    directory = store.directory.absolute()
    manifest = backup.verify_snapshot(directory, state)
    entries = manifest['files']
    saved = directory / ('backup-' + state.transition_id)
    root = Path(system_root)
    if any(backup._exists(root / path) for path in (backup.EXITRD,
           'run/initramfs/shutdown', 'etc/systemd/system/sonoscdplayer-exitrd.service')):
        raise TransitionError('experimental exitrd must remain disabled')
    sources = backup._sources(Path(player_config), Path(boot_directory), root)
    if set(sources) - set(entries):
        raise TransitionError('unexpected installed shutdown hook')
    # A missing originally installed hook is recoverable from the snapshot.
    for name in entries.keys() - sources.keys():
        sources[name] = (root / backup.HOOK_DIRECTORY / name.removeprefix('hook-'), True)
    plan = {}
    for name, (path, _) in sources.items():
        data, current = backup._record(path, False)
        record = entries[name]
        if record is None:
            plan[name] = (path, None, None, current)
            continue
        old = backup._read_file(saved / name, private=True)[0]
        if _metadata(record, old) != record:
            raise TransitionError('snapshot artifact changed during recovery')
        payload = old
        if name == 'player.toml':
            if data is None:
                raise TransitionError('missing player TOML; unrelated settings cannot be verified')
            payload = _player_payload(old, data, state, neutral=neutral)
        if name == 'boot-config.txt':
            safe = activation._neutral_config(old, state)
            if (data not in (old, safe, None) and not
                    _authorized_final_firmware(store, state, manifest, data)):
                raise TransitionError('firmware config changed outside transition; manual recovery required')
            payload = safe if neutral else old
        disabled = neutral and (name == 'shutdown-display' or name.startswith('hook-'))
        expected = _metadata(record, payload, disabled=disabled)
        if expected['mode'] & ~0o777:
            raise TransitionError('unsupported rollback artifact permissions')
        plan[name] = (path, payload, expected, current)
    return manifest, plan


def _apply(store, state, manifest, plan, *, neutral):
    # During rollback, suppress every project shutdown program before changing
    # the runtime configuration. The coordinator has already quiesced readers.
    # Firmware is neutralized first; on recovery completion it is restored last.
    def order(name):
        if name == 'boot-config.txt':
            return 0 if neutral else 3
        if name == 'shutdown-display' or name.startswith('hook-'):
            return 1
        return 2
    for name in sorted(plan, key=lambda n: (order(n), n)):
        if store.load() != state:
            raise TransitionError('display transition changed during rollback')
        _install(*plan[name])
    if backup.verify_snapshot(store.directory, state) != manifest:
        raise TransitionError('snapshot changed during recovery')
    for path, _, expected, _ in plan.values():
        if backup._record(path, False)[1] != expected:
            raise TransitionError('rollback artifact changed before completion')
        # A prior attempt may have replaced a file but failed to sync its
        # parent directory. Re-sync even if this attempt made no changes.
        if expected is not None:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        if path.parent.exists():
            backup._sync_directory(path.parent)


def restore_for_shutdown(store, state, *, boot_id, player_config, boot_directory,
                         system_root, display_quiesced):
    """Restore old runtime bytes with neutral firmware and disabled hooks.

    A failed/interrupted operation stays rollback_required; retry from the
    verified backup, never from staging. The coordinator must display any
    return-swap instructions before quiescing and then power off. The boolean
    is an explicit caller contract, not a hardware or service probe.
    """
    _identifier(boot_id)
    if (display_quiesced is not True or state.phase != 'rollback_required' or
            state.boot_id != boot_id):
        raise TransitionError('rollback requires quiesced display in the recovery boot')
    manifest, plan = _plan(store, state, player_config=player_config,
                           boot_directory=boot_directory, system_root=system_root, neutral=True)
    _apply(store, state, manifest, plan, neutral=True)
    return store.mark_restored(state, boot_id=boot_id)


def finish_recovery(store, state, *, boot_id, player_config, boot_directory,
                    system_root, physical_verified, display_quiesced):
    """Restore firmware and executable modes after verified physical return.

    Keep normal services gated until this operation succeeds. The caller must
    verify the old display locally in a different boot, without relying on
    the boot ID alone. No new trial or shutdown is initiated here.
    """
    _identifier(boot_id)
    if (physical_verified is not True or display_quiesced is not True or
            state.phase != 'restored' or state.boot_id == boot_id):
        raise TransitionError('recovery requires a verified return in a subsequent boot')
    manifest, plan = _plan(store, state, player_config=player_config,
                           boot_directory=boot_directory, system_root=system_root, neutral=False)
    _apply(store, state, manifest, plan, neutral=False)
    return store.finish_restore(state, boot_id=boot_id)
