#!/usr/bin/env python3
"""Build a prepared display transition without touching installed artifacts.

The privileged coordinator must serialize configuration and installation changes.
This helper is intentionally not an activation command. The snapshot is the
source of the candidate TOML and firmware configuration, and remains untouched.
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))

from tools.configure import replace_values
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionState


def _candidate_config(raw, state):
    expected = tomllib.loads(raw)
    expected['display'] = asdict(state.candidate)
    result = replace_values(raw, {('display', key): value
                                  for key, value in expected['display'].items()})
    if tomllib.loads(result) != expected:
        raise TransitionError('candidate TOML changes unrelated settings')
    return result.encode('utf-8')


def _snapshot(directory, state):
    manifest = backup.verify_snapshot(directory, state)
    source = directory / ('backup-' + state.transition_id)
    raw, _ = backup._read_file(source / 'manifest.json', backup.MAX_MANIFEST_BYTES,
                               private=True)
    return source, manifest, hashlib.sha256(raw).hexdigest()


def _plan(source, manifest):
    files = manifest['files']
    splash = any(files[name] is not None for name in
                 ('boot-display.bin', 'boot-ssd1327.bin'))
    native, scripts = [], []
    for name in sorted(files):
        if name.startswith('hook-'):
            data, _ = backup._read_file(source / name, private=True)
            (native if data.startswith(b'\x7fELF') else scripts).append(name)
    return splash, files['shutdown-display'] is not None, native, scripts


def _expected_names(splash, renderer, native, scripts):
    expected = {'player.toml', 'boot-config.txt', *native, *scripts}
    if splash:
        expected.add('boot-display.bin')
    if renderer:
        expected.add('shutdown-display')
    return expected


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise TransitionError('duplicate staging manifest key')
        result[key] = value
    return result


def _payload(path, *, elf=False):
    data, _ = backup._read_file(path)
    if not data or (elf and not data.startswith(b'\x7fELF')):
        raise TransitionError('empty or invalid staged build artifact: ' + path.name)
    return data


def stage_transition(directory, state, *, splash_assembler=None, python=sys.executable,
                     run=subprocess.run):
    """Build and publish the candidate files, returning the staging directory.

    Only installed screen types are rebuilt. An installed legacy splash is
    migrated to display.bin in the candidate; its old bytes remain in backup.
    Non-ELF shutdown hooks are copied unchanged. No install helper is called.
    The caller must supply a trusted Python interpreter and splash assembler.
    """
    if not isinstance(state, TransitionState) or state.phase != 'prepared':
        raise TransitionError('staging requires a prepared display transition')
    directory = Path(directory).absolute()
    source, manifest, snapshot_hash = _snapshot(directory, state)
    splash, renderer, native, scripts = _plan(source, manifest)
    if splash and (splash_assembler is None or not Path(splash_assembler).is_file()):
        raise TransitionError('installed splash requires a splash assembler')
    destination = directory / ('stage-' + state.transition_id)
    if os.path.lexists(destination):
        raise TransitionError('display transition staging already exists')
    work = Path(tempfile.mkdtemp(prefix='.stage-', dir=directory))
    try:
        build = work / 'build'
        build.mkdir(mode=0o700)
        config = work / 'player.toml'
        raw, _ = backup._read_file(source / 'player.toml', private=True)
        backup._write_file(config, _candidate_config(raw.decode('utf-8'), state))
        env = os.environ | {'DISPLAY_CONFIG': str(config), 'PYTHON': str(python),
                            'PYTHONDONTWRITEBYTECODE': '1'}

        def command(args, *, build_dir=build):
            run([str(arg) for arg in args], cwd=ROOT,
                env=env | {'BUILD_DIR': str(build_dir)}, check=True)

        if splash:
            splash_source = build / 'display.splash'
            splash_output = build / 'display.bin'
            command([python, ROOT / 'tools/build_display_splash.py',
                     '--display-config', config, '-o', splash_source])
            command([python, Path(splash_assembler).resolve(), splash_source,
                     '-o', splash_output])
            backup._write_file(work / 'boot-display.bin', _payload(splash_output))
        boot_output = build / 'config.txt'
        args = [python, ROOT / 'tools/boot_config.py', '--player-config', config,
                '--config-txt', source / 'boot-config.txt', '--output', boot_output]
        if splash:
            args.extend(('--splash', 'display.bin'))
        command(args)
        backup._write_file(work / 'boot-config.txt', _payload(boot_output))
        if renderer:
            output = build / 'renderer'
            command(['sh', ROOT / 'tools/build_shutdown_renderer.sh'], build_dir=output)
            backup._write_file(work / 'shutdown-display',
                               _payload(output / 'sonoscdplayer-shutdown-display', elf=True))
        if native:
            output = build / 'hook'
            command(['sh', ROOT / 'tools/build_final_shutdown_hook.sh'], build_dir=output)
            data = _payload(output / 'sonoscdplayer-final-shutdown-hook', elf=True)
            for name in native:
                backup._write_file(work / name, data)
        for name in scripts:
            data, _ = backup._read_file(source / name, private=True)
            backup._write_file(work / name, data)
        shutil.rmtree(build)
        # Refuse a snapshot changed during compilation before publishing anything.
        if _snapshot(directory, state)[2] != snapshot_hash:
            raise TransitionError('snapshot changed during staging')
        if {path.name for path in work.iterdir()} != _expected_names(
                splash, renderer, native, scripts):
            raise TransitionError('unexpected or missing staged artifact')
        files = {}
        for path in sorted(work.iterdir()):
            data, _ = backup._read_file(path, private=True)
            files[path.name] = {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
        record = {'version': 1, 'transition_id': state.transition_id,
                  'candidate': asdict(state.candidate), 'snapshot_sha256': snapshot_hash,
                  'files': files}
        payload = (json.dumps(record, sort_keys=True, indent=2) + '\n').encode('utf-8')
        if len(payload) > backup.MAX_MANIFEST_BYTES:
            raise TransitionError('staging manifest too large')
        backup._write_file(work / 'manifest.json', payload)
        backup._sync_directory(work)
        os.rename(work, destination)
        backup._sync_directory(directory)
        return destination
    finally:
        if work.exists():
            shutil.rmtree(work)


def verify_stage(directory, state):
    """Verify the candidate, original snapshot and exact staged artifact set."""
    directory = Path(directory).absolute()
    source, manifest, snapshot_hash = _snapshot(directory, state)
    stage = directory / ('stage-' + state.transition_id)
    backup._private_directory(stage)
    raw, _ = backup._read_file(stage / 'manifest.json', backup.MAX_MANIFEST_BYTES, private=True)
    try:
        record = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, UnicodeError) as exc:
        raise TransitionError('invalid staging manifest') from exc
    if (type(record) is not dict or set(record) != {'version', 'transition_id', 'candidate',
            'snapshot_sha256', 'files'} or type(record['version']) is not int or
            record['version'] != 1 or record['transition_id'] != state.transition_id or
            record['candidate'] != asdict(state.candidate) or
            record['snapshot_sha256'] != snapshot_hash):
        raise TransitionError('staging manifest does not match transition')
    splash, renderer, native, scripts = _plan(source, manifest)
    expected = _expected_names(splash, renderer, native, scripts)
    files = record['files']
    if type(files) is not dict or set(files) != expected or {
            path.name for path in stage.iterdir()} != expected | {'manifest.json'}:
        raise TransitionError('unexpected or missing staged artifact')
    for name in expected:
        data, _ = backup._read_file(stage / name, private=True)
        if files[name] != {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}:
            raise TransitionError('staged artifact checksum mismatch')
        if name == 'player.toml':
            original, _ = backup._read_file(source / name, private=True)
            if data != _candidate_config(original.decode('utf-8'), state):
                raise TransitionError('staged candidate configuration mismatch')
    return record
