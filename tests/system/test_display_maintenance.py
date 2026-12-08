"""Exercise setup maintenance checks and real shell locking on temporary paths."""
from dataclasses import replace
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import pytest

from tools import setup_preflight as preflight
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionStore

ROOT = Path(__file__).resolve().parents[2]
GATES = ROOT / 'systemd/display-transition-gate'


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / 'system'
    config = root / 'etc/sonoscdplayer/player.toml'
    config.parent.mkdir(parents=True)
    config.write_text('[display]\ncontroller = "ssd1327"\n')
    state = TransitionStore(root / preflight.DISPLAY_STATE)
    return root, config, state


def initialize(store):
    store.directory.mkdir(parents=True, mode=0o700)
    (store.directory / 'runtime.lock').touch(mode=0o600)
    return store.initialize(DisplayPins())


def set_phase(store, phase):
    state = initialize(store)
    if phase == 'confirmed':
        return state
    boot = str(uuid.uuid4())
    state = store.prepare(state, replace(state.confirmed, controller='ssd1351'), boot_id=boot)
    if phase == 'prepared':
        return state
    state = store.arm(state, boot_id=boot)
    if phase == 'armed':
        return state
    boot = str(uuid.uuid4())
    state = store.observe_boot(state, boot_id=boot, now_ns=1, timeout_ns=100)
    if phase == 'pending_confirmation':
        return state
    state = store.request_rollback(state, boot_id=boot)
    if phase == 'rollback_required':
        return state
    return store.mark_restored(state, boot_id=boot)


def check(installation):
    root, config, _ = installation
    return preflight.display_maintenance_mode(ROOT, system_root=root, player_config=config)


def install_guard(installation, kind):
    root, _, _ = installation
    if kind == 'unit':
        target = root / 'etc/systemd/system/sonoscdplayer-display-transition.service'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    elif kind == 'gate':
        relative = Path('sonoscdplayer-oled.service.d/50-display-transition-gate.conf')
        target = root / 'etc/systemd/system' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(GATES / relative, target)
    else:
        target = root / 'usr/lib/systemd/system-shutdown/sonoscdplayer-final-screen'
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(GATES / 'late-shutdown-hook', target)
        target.chmod(0o755)
    return target


def test_ordinary_install_without_state_is_unchanged(installation):
    assert check(installation) == 'ordinary'
    assert not installation[2].directory.exists()


def test_initialized_but_not_gated_is_ordinary_and_read_only(installation):
    store = installation[2]
    initialize(store)
    # Prove the preflight doesn't call load() or create any lock files.
    (store.directory / 'transition.lock').unlink()
    before = (store.directory / 'transition.json').read_bytes()
    assert check(installation) == 'ordinary'
    assert (store.directory / 'transition.json').read_bytes() == before
    assert not (store.directory / 'transition.lock').exists()


@pytest.mark.parametrize('kind', ['unit', 'gate', 'hook'])
def test_managed_install_requires_existing_state(installation, kind):
    install_guard(installation, kind)
    with pytest.raises(ValueError, match='no state'):
        check(installation)
    assert not installation[2].directory.exists()


@pytest.mark.parametrize('kind', ['unit', 'gate', 'hook'])
def test_confirmed_managed_install_uses_guarded_hook(installation, kind):
    initialize(installation[2])
    install_guard(installation, kind)
    assert check(installation) == 'guarded'


@pytest.mark.parametrize('phase', ['prepared', 'armed', 'pending_confirmation',
                                   'rollback_required', 'restored'])
def test_open_transition_refuses_setup(installation, phase):
    store = installation[2]
    set_phase(store, phase)
    before = (store.directory / 'transition.json').read_bytes()
    with pytest.raises(ValueError, match=phase):
        check(installation)
    assert (store.directory / 'transition.json').read_bytes() == before


@pytest.mark.parametrize('damage', ['missing', 'corrupt', 'wrong_mode', 'missing_lock', 'symlink_lock'])
def test_incomplete_or_damaged_state_refuses_setup(installation, damage):
    store = installation[2]
    initialize(store)
    state = store.directory / 'transition.json'
    lock = store.directory / 'runtime.lock'
    if damage == 'missing':
        state.unlink()
    elif damage == 'corrupt':
        state.write_text('{"version": 1, "state": {"phase": "confirmed"}}')
    elif damage == 'wrong_mode':
        state.chmod(0o644)
    elif damage == 'missing_lock':
        lock.unlink()
    else:
        lock.unlink()
        lock.symlink_to(state)
    with pytest.raises((ValueError, OSError)):
        check(installation)


def test_changed_display_configuration_refuses_setup(installation):
    initialize(installation[2])
    installation[1].write_text('[display]\ncontroller = "ssd1351"\n')
    with pytest.raises(ValueError, match='differs'):
        check(installation)


@pytest.mark.parametrize('kind', ['legacy', 'disabled_native', 'additional', 'symlink'])
def test_managed_install_rejects_unguarded_or_duplicate_hooks(installation, kind):
    initialize(installation[2])
    install_guard(installation, 'unit')
    hook = install_guard(installation, 'hook')
    if kind == 'legacy':
        hook.write_text('#!/bin/sh\nexit 0\n')
    elif kind == 'disabled_native':
        hook.write_bytes(b'\x7fELFlegacy')
        hook.chmod(0o644)
    elif kind == 'additional':
        shutil.copyfile(hook, hook.with_name('sonoscdplayer-other'))
    else:
        target = hook.with_name('other')
        hook.rename(target)
        hook.symlink_to(target)
    with pytest.raises(ValueError, match='Unexpected shutdown hook'):
        check(installation)


@pytest.mark.parametrize('kind', ['config', 'binary'])
def test_managed_install_rejects_experimental_exitrd(installation, kind):
    root, config, store = installation
    initialize(store)
    install_guard(installation, 'unit')
    if kind == 'config':
        config.write_text(config.read_text() + '\n[service]\nexperimental_safe_screen = true\n')
    else:
        path = root / 'usr/local/libexec/sonoscdplayer-exitrd/shutdown'
        path.parent.mkdir(parents=True)
        path.touch()
    with pytest.raises(ValueError, match='exitrd'):
        check(installation)


def run_screens(installation, *args, inherited_lock=False):
    root, config, store = installation
    env = dict(os.environ, SHUTDOWN_SCREENS_ROOT=str(root), DISPLAY_CONFIG=str(config),
               PYTHON=sys.executable, HOME=str(root), SPLASH_ASSEMBLER='',
               BOOT_DIR='/boot/firmware')
    cmd = ['sh', str(ROOT / 'tools/install_screens.sh'), *args]
    if inherited_lock:
        cmd = ['bash', '-c', 'exec 9<"$1"; shift; flock -n 9; exec "$@"',
               'maintenance-test', str(store.directory / 'runtime.lock'), *cmd]
    return subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=10)


@pytest.mark.parametrize('dry_run', [False, True])
def test_direct_screen_installer_refuses_recovery_before_writes(installation, dry_run):
    root, _, store = installation
    set_phase(store, 'restored')
    renderer = root / 'usr/local/libexec/sonoscdplayer-shutdown-display'
    renderer.parent.mkdir(parents=True)
    renderer.write_bytes(b'old renderer')
    renderer.chmod(0o644)
    result = run_screens(installation, *(['--dry-run'] if dry_run else []))
    assert result.returncode == 3 and 'restored' in result.stderr
    assert renderer.read_bytes() == b'old renderer'
    assert renderer.stat().st_mode & 0o777 == 0o644


def test_direct_screen_installer_refuses_competing_runtime_lock(installation):
    store = installation[2]
    initialize(store)
    with (store.directory / 'runtime.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = run_screens(installation)
    assert result.returncode == 3 and 'running' in result.stderr


@pytest.mark.parametrize('inherited_lock', [False, True])
def test_confirmed_screen_installer_accepts_own_or_inherited_lock(installation, inherited_lock):
    initialize(installation[2])
    result = run_screens(installation, inherited_lock=inherited_lock)
    assert result.returncode == 0, result.stderr
    assert 'Done.' in result.stdout
    with (installation[2].directory / 'runtime.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_uninitialized_screen_installer_remains_usable(installation):
    result = run_screens(installation)
    assert result.returncode == 0, result.stderr
    assert not installation[2].directory.exists()
