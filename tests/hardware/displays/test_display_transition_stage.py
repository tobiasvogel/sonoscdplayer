"""Staging orchestration tests with isolated installations and fake builders."""
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import tomllib
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools import stage_display_transition as staging
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore
from sonoscdplayer.hardware.displays import transition_backup as backup


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / 'system'
    boot = root / 'boot/firmware'
    boot.mkdir(parents=True)
    player = root / 'player.toml'
    player.write_text('# retain this comment\n[streaming]\nmax_buffer_mib = 32\n'
                      '[display]\ncontroller = "ssd1327"\n')
    (boot / 'config.txt').write_text('# original firmware\n')
    directory = tmp_path / 'state'
    directory.mkdir(mode=0o700)
    store = TransitionStore(directory)
    old = DisplayPins()
    state = store.prepare(store.initialize(old), replace(old, controller='ssd1351',
                          rotation=90), boot_id=str(uuid.uuid4()))
    return directory, state, root, boot, player


def add(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def snapshot(installation):
    directory, state, root, boot, player = installation
    return backup.create_snapshot(directory, state, player_config=player,
                                  boot_directory=boot, system_root=root)


class Builders:
    def __init__(self, *, fail=None, invalid=False):
        self.calls = []
        self.fail = fail
        self.invalid = invalid

    def __call__(self, args, *, cwd, env, check):
        assert check and cwd == staging.ROOT
        name = Path(args[1]).name
        self.calls.append(name)
        config = Path(env['DISPLAY_CONFIG'])
        build = Path(env['BUILD_DIR'])
        assert build.is_relative_to(config.parent)
        assert tomllib.loads(config.read_text())['display']['controller'] == 'ssd1351'
        if name == self.fail:
            raise subprocess.CalledProcessError(1, args)
        if name == 'build_display_splash.py':
            add(Path(args[-1]), b'splash source')
        elif name == 'assembler.py':
            add(Path(args[-1]), b'new splash')
        elif name == 'boot_config.py':
            assert Path(args[args.index('--config-txt') + 1]).name == 'boot-config.txt'
            add(Path(args[args.index('--output') + 1]), b'# candidate firmware\n')
        elif name == 'build_shutdown_renderer.sh':
            add(build / 'sonoscdplayer-shutdown-display',
                b'bad' if self.invalid else b'\x7fELFnew renderer')
        elif name == 'build_final_shutdown_hook.sh':
            add(build / 'sonoscdplayer-final-shutdown-hook', b'\x7fELFnew hook')
        else:
            raise AssertionError(name)


def test_full_stage_keeps_live_files_and_snapshot_unchanged(installation, tmp_path):
    directory, state, root, boot, player = installation
    legacy = add(boot / 'ssd1327.bin', b'old splash')
    renderer = add(root / backup.SHUTDOWN_DISPLAY, b'\x7fELFold renderer')
    hook = add(root / backup.HOOK_DIRECTORY / 'sonoscdplayer-final-screen', b'\x7fELFold hook')
    script = add(root / backup.HOOK_DIRECTORY / 'sonoscdplayer-script', b'#!/bin/sh\n')
    sources = [legacy, renderer, hook, script, player, boot / 'config.txt']
    original = {p: p.read_bytes() for p in sources}
    saved = snapshot(installation)
    original_backup = {p.name: p.read_bytes() for p in saved.iterdir()}
    assembler = add(tmp_path / 'assembler.py', b'# fake')
    run = Builders()
    stage = staging.stage_transition(directory, state, splash_assembler=assembler, run=run)
    record = staging.verify_stage(directory, state)
    assert record['candidate']['rotation'] == 90
    assert set(record['files']) == {'player.toml', 'boot-config.txt', 'boot-display.bin',
                                    'shutdown-display', 'hook-sonoscdplayer-final-screen',
                                    'hook-sonoscdplayer-script'}
    assert (stage / 'boot-display.bin').read_bytes() == b'new splash'
    assert (stage / 'hook-sonoscdplayer-script').read_bytes() == script.read_bytes()
    assert '# retain this comment' in (stage / 'player.toml').read_text()
    assert tomllib.loads((stage / 'player.toml').read_text())['streaming']['max_buffer_mib'] == 32
    assert {p: p.read_bytes() for p in sources} == original
    assert {p.name: p.read_bytes() for p in saved.iterdir()} == original_backup
    assert not (boot / 'display.bin').exists()
    assert TransitionStore(directory).load() == state
    assert run.calls == ['build_display_splash.py', 'assembler.py', 'boot_config.py',
                         'build_shutdown_renderer.sh', 'build_final_shutdown_hook.sh']


def test_missing_optional_artifacts_are_not_installed(installation):
    directory, state, *_ = installation
    snapshot(installation)
    run = Builders()
    staging.stage_transition(directory, state, run=run)
    assert run.calls == ['boot_config.py']
    assert set(staging.verify_stage(directory, state)['files']) == {'player.toml', 'boot-config.txt'}


def test_missing_assembler_refused(installation):
    directory, state, _, boot, _ = installation
    add(boot / 'display.bin', b'old splash')
    snapshot(installation)
    run = Builders()
    with pytest.raises(TransitionError, match='assembler'):
        staging.stage_transition(directory, state, run=run)
    assert not run.calls
    assert not list(directory.glob('*stage-*'))


@pytest.mark.parametrize('invalid', [False, True])
def test_build_failure_cleans_staging(installation, invalid):
    directory, state, root, *_ = installation
    add(root / backup.SHUTDOWN_DISPLAY, b'\x7fELFold')
    snapshot(installation)
    run = Builders(fail=None if invalid else 'build_shutdown_renderer.sh', invalid=invalid)
    with pytest.raises(TransitionError if invalid else subprocess.CalledProcessError):
        staging.stage_transition(directory, state, run=run)
    assert not list(directory.glob('*stage-*'))
    backup.verify_snapshot(directory, state)


def test_existing_stage_not_overwritten(installation):
    directory, state, *_ = installation
    snapshot(installation)
    staging.stage_transition(directory, state, run=Builders())
    with pytest.raises(TransitionError, match='already exists'):
        staging.stage_transition(directory, state, run=Builders())
    staging.verify_stage(directory, state)


def test_changed_stage_refused(installation):
    directory, state, *_ = installation
    snapshot(installation)
    stage = staging.stage_transition(directory, state, run=Builders())
    (stage / 'boot-config.txt').write_text('corrupt')
    with pytest.raises(TransitionError, match='checksum'):
        staging.verify_stage(directory, state)


def test_extra_stage_file_refused(installation):
    directory, state, *_ = installation
    snapshot(installation)
    stage = staging.stage_transition(directory, state, run=Builders())
    add(stage / 'unexpected', b'extra')
    with pytest.raises(TransitionError, match='unexpected'):
        staging.verify_stage(directory, state)


def test_changed_snapshot_refused(installation):
    directory, state, *_ = installation
    saved = snapshot(installation)
    staging.stage_transition(directory, state, run=Builders())
    (saved / 'boot-config.txt').write_text('corrupt')
    with pytest.raises(TransitionError, match='checksum'):
        staging.verify_stage(directory, state)


def test_nonprepared_state_refused(installation):
    directory, state, *_ = installation
    armed = TransitionStore(directory).arm(state, boot_id=state.boot_id)
    with pytest.raises(TransitionError, match='prepared'):
        staging.stage_transition(directory, armed, run=Builders())


def test_symlink_state_directory_refused(installation, tmp_path):
    directory, state, *_ = installation
    snapshot(installation)
    alias = tmp_path / 'alias'
    alias.symlink_to(directory, target_is_directory=True)
    with pytest.raises(TransitionError, match='unsafe'):
        staging.stage_transition(alias, state, run=Builders())


def test_missing_stage_artifact_refused(installation):
    directory, state, *_ = installation
    snapshot(installation)
    stage = staging.stage_transition(directory, state, run=Builders())
    (stage / 'boot-config.txt').unlink()
    with pytest.raises(TransitionError, match='missing'):
        staging.verify_stage(directory, state)
