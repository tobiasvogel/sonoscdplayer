"""Two-phase display activation primitives; deliberately no CLI or service hooks.

The privileged coordinator must serialize configuration/install operations,
invoke arm_for_shutdown only during controlled poweroff, and gate ALL display
and player services on the result of activate_trial. A boot ID does not prove
power removal. Firmware runs before Linux: the trial boot uses a neutral boot
config, not either controller's splash or reset setup. Candidate firmware is
reserved for later confirmation; recovery and service gating are separate work.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from tools import boot_config, stage_display_transition as staging
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore, _identifier


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _neutral_config(raw, state):
    """Remove only managed display firmware actions; keep early LED settings.

    Refuse unmanaged display GPIO/splash settings and includes rather than
    claiming a neutral trial for a configuration we cannot fully inspect.
    """
    pins = {state.confirmed.dc_pin, state.confirmed.rst_pin,
            state.candidate.dc_pin, state.candidate.rst_pin}
    kept, inside, seen = [], False, False
    for line in raw.decode('utf-8').splitlines(keepends=True):
        text = line.strip()
        if text == boot_config.BEGIN:
            if inside or seen:
                raise TransitionError('ambiguous managed firmware block')
            inside = seen = True
        elif text == boot_config.END:
            if not inside:
                raise TransitionError('unmatched managed firmware block')
            inside = False
        elif text and not text.startswith('#'):
            gpio = boot_config.GPIO_LINE.match(line)
            assigned = boot_config._pins(gpio.group(1)) if gpio else set()
            touches = bool(assigned & pins)
            splash = boot_config.SPLASH_LINE.match(line)
            if text.split()[0].lower() == 'include':
                raise TransitionError('firmware includes require manual preflight')
            if touches or splash:
                if not inside:
                    raise TransitionError('unmanaged display firmware setting')
                if touches and text != f'gpio={state.confirmed.rst_pin}=op,dh':
                    raise TransitionError('unexpected managed display GPIO setting')
                # No managed firmware display access before the trial is confirmed.
                continue
            if inside and not (gpio or text == '[all]'):
                raise TransitionError('unknown managed firmware setting')
        kept.append(line)
    if inside:
        raise TransitionError('unclosed managed firmware block')
    return ''.join(kept).encode('utf-8')


def _read_private(path):
    return backup._read_file(path, private=True)[0]


def _verified(store, state, player_config, boot_directory, system_root):
    if store.load() != state:
        raise TransitionError('stale display transition state')
    directory = store.directory.absolute()
    original = backup.verify_snapshot(directory, state)
    staged = staging.verify_stage(directory, state)
    root = Path(system_root)
    if any(backup._exists(root / path) for path in (backup.EXITRD,
           'run/initramfs/shutdown', 'etc/systemd/system/sonoscdplayer-exitrd.service')):
        raise TransitionError('experimental exitrd must remain disabled')
    sources = backup._sources(Path(player_config), Path(boot_directory), root)
    if set(sources) != set(original['files']):
        raise TransitionError('installed artifact set changed since snapshot')
    snapshot = directory / ('backup-' + state.transition_id)
    stage = directory / ('stage-' + state.transition_id)
    neutral = _neutral_config(_read_private(snapshot / 'boot-config.txt'), state)
    return original['files'], staged['files'], sources, snapshot, stage, neutral


def _check_live(entries, sources, *, neutral=None):
    for name, (path, required) in sources.items():
        _, record = backup._record(path, required)
        expected = entries[name]
        if name == 'boot-config.txt' and neutral is not None:
            expected = expected | {'sha256': _digest(neutral), 'size': len(neutral)}
        if record != expected:
            raise TransitionError('installed artifact changed: ' + name)


def _replace_existing(path, data, previous):
    """Durably replace one existing file, retaining its recorded metadata.

    The caller must prevent concurrent writers. This is not a multi-file
    transaction. The persistent transition phase precedes any live write.
    """
    current, record = backup._record(path, True)
    if record != previous:
        raise TransitionError('installed artifact changed before replacement')
    if current == data:
        return
    if previous['mode'] & ~0o777:
        raise TransitionError('unsupported installed artifact permissions')
    fd, name = tempfile.mkstemp(prefix='.display-transition-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            info = os.fstat(stream.fileno())
            if (info.st_uid, info.st_gid) != (previous['uid'], previous['gid']):
                os.fchown(stream.fileno(), previous['uid'], previous['gid'])
            if stat.S_IMODE(info.st_mode) != previous['mode']:
                os.fchmod(stream.fileno(), previous['mode'])
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if backup._record(path, True)[1] != previous:
            raise TransitionError('installed artifact changed before publication')
        os.replace(name, path)
        backup._sync_directory(path.parent)
        expected = previous | {'sha256': _digest(data), 'size': len(data)}
        if backup._record(path, True)[1] != expected:
            raise TransitionError('installed artifact verification failed')
    finally:
        Path(name).unlink(missing_ok=True)


def _marker(state, stage, neutral):
    return (json.dumps({'version': 1, 'transition_id': state.transition_id,
                        'armed_boot_id': state.boot_id,
                        'stage_sha256': _digest(_read_private(stage / 'manifest.json')),
                        'neutral_sha256': _digest(neutral)}, sort_keys=True) + '\n').encode()


def arm_for_shutdown(store: TransitionStore, state, *, boot_id, player_config,
                     boot_directory, system_root):
    """Arm a prepared switch and neutralize firmware for the next boot only.

    Call only as part of controlled poweroff; old runtime and native shutdown
    binaries remain untouched. Failure after arm requires recovery, not cancel.
    """
    if state.phase != 'prepared' or state.boot_id != boot_id:
        raise TransitionError('shutdown arming requires the preparation boot')
    entries, _, sources, _, stage, neutral = _verified(
        store, state, player_config, boot_directory, system_root)
    _check_live(entries, sources)
    marker = store.directory / ('firmware-ready-' + state.transition_id)
    if backup._exists(marker):
        raise TransitionError('firmware readiness marker already exists')
    armed = store.arm(state, boot_id=boot_id)
    _replace_existing(sources['boot-config.txt'][0], neutral, entries['boot-config.txt'])
    _check_live(entries, sources, neutral=neutral)
    backup._write_file(marker, _marker(armed, stage, neutral))
    backup._sync_directory(store.directory)
    return armed


def _trial_payload(name, staged, stage, snapshot, state):
    data = _read_private(stage / name)
    if staged[name] != {'sha256': _digest(data), 'size': len(data)}:
        raise TransitionError('staged artifact changed during activation')
    if name == 'player.toml' and state.candidate.adopt_boot_splash:
        # The neutral trial has no firmware splash to adopt. Keep the actual
        # staged candidate untouched; confirmation may enable adoption later.
        trial = replace(state, candidate=replace(state.candidate, adopt_boot_splash=False))
        raw = _read_private(snapshot / 'player.toml').decode('utf-8')
        data = staging._candidate_config(raw, trial)
    return data


def _runtime_plan(entries, staged, stage, snapshot, state):
    expected, payloads = dict(entries), {}
    for name in sorted(staged, key=lambda name: (name == 'player.toml', name)):
        if name.startswith('boot-'):
            continue
        data = _trial_payload(name, staged, stage, snapshot, state)
        payloads[name] = data
        expected[name] = entries[name] | {'sha256': _digest(data), 'size': len(data)}
    return expected, payloads


def _trial_marker(state, stage, expected):
    return (json.dumps({'version': 1, 'transition_id': state.transition_id,
                        'trial_boot_id': state.boot_id,
                        'stage_sha256': _digest(_read_private(stage / 'manifest.json')),
                        'player_sha256': expected['player.toml']['sha256']},
                       sort_keys=True) + '\n').encode()


def activate_trial(store: TransitionStore, state, *, boot_id, now_ns, timeout_ns,
                   player_config, boot_directory, system_root):
    """Install candidate Linux artifacts once, before any display service starts.

    The firmware remains neutral throughout the trial. An interrupted activation
    must be recovered, never retried as a new trial. On any exception the caller
    must gate services and arrange rollback; no systemd actions occur here.
    """
    _identifier(boot_id)
    if state.phase != 'armed' or state.boot_id == boot_id:
        raise TransitionError('trial activation requires a different boot')
    if store.load() != state:
        raise TransitionError('stale display transition state')
    try:
        entries, staged, sources, snapshot, stage, neutral = _verified(
            store, state, player_config, boot_directory, system_root)
        marker = store.directory / ('firmware-ready-' + state.transition_id)
        ready = store.directory / ('trial-ready-' + state.transition_id)
        if not backup._exists(marker) or _read_private(marker) != _marker(state, stage, neutral):
            raise TransitionError('firmware preparation is incomplete or changed')
        if backup._exists(ready):
            raise TransitionError('unexpected trial readiness marker')
        _check_live(entries, sources, neutral=neutral)
        expected, payloads = _runtime_plan(entries, staged, stage, snapshot, state)
        # Record the single trial boot BEFORE changing any Linux artifact.
        pending = store.observe_boot(state, boot_id=boot_id, now_ns=now_ns, timeout_ns=timeout_ns)
        for name, data in payloads.items():
            _replace_existing(sources[name][0], data, entries[name])
        # Keep the original firmware and splash bytes in backup. Only the
        # neutral config is live; final firmware publication belongs to confirm.
        _check_live(expected, sources, neutral=neutral)
        backup._write_file(ready, _trial_marker(pending, stage, expected))
        backup._sync_directory(store.directory)
    except Exception:
        # A failed trial, including a failed preflight in the new boot, must
        # not be retried on a later boot. The coordinator must arrange recovery.
        current = store.load()
        if (current is not None and current.transition_id == state.transition_id and
                current.phase in ('armed', 'pending_confirmation')):
            store.request_rollback(current, boot_id=boot_id)
        raise
    return pending


def verify_trial_ready(store: TransitionStore, state, *, boot_id, now_ns,
                       player_config, boot_directory, system_root):
    """Read-only gate for the trial service; never renew the deadline."""
    if (state.phase != 'pending_confirmation' or state.boot_id != boot_id or
            type(now_ns) is not int or not 0 <= now_ns < state.deadline_ns):
        raise TransitionError('no valid trial window in this boot')
    entries, staged, sources, snapshot, stage, neutral = _verified(
        store, state, player_config, boot_directory, system_root)
    expected, _ = _runtime_plan(entries, staged, stage, snapshot, state)
    ready = store.directory / ('trial-ready-' + state.transition_id)
    if not backup._exists(ready) or _read_private(ready) != _trial_marker(state, stage, expected):
        raise TransitionError('trial activation is incomplete or changed')
    _check_live(expected, sources, neutral=neutral)
