"""Two-phase activation with a synthetic filesystem; never touches hardware."""
from dataclasses import replace
from pathlib import Path
import sys
import tomllib
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools import activate_display_transition as activation
from tools import boot_config, stage_display_transition as staging
from sonoscdplayer.hardware.displays import transition_backup as backup
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.transition import TransitionError, TransitionStore


@pytest.fixture
def prepared(tmp_path):
    root = tmp_path / 'system'
    boot = root / 'boot/firmware'
    boot.mkdir(parents=True)
    player = root / 'player.toml'
    player.write_text('# preserve\n[streaming]\nmax_buffer_mib = 32\n'
                      '[display]\ncontroller = "ssd1327"\n')
    config = boot / 'config.txt'
    config.write_text('dtparam=spi=on\n' + boot_config.BEGIN + '\n[all]\n'
                      'gpio=12=op,dh\ngpio=13=op,dl\ngpio=24=op,dh\n'
                      'splash_screen=display.bin\n' + boot_config.END + '\n')
    (boot / 'display.bin').write_bytes(b'old splash')
    renderer = root / backup.SHUTDOWN_DISPLAY
    renderer.parent.mkdir(parents=True)
    renderer.write_bytes(b'\x7fELFold renderer')
    renderer.chmod(0o755)
    hook = root / backup.HOOK_DIRECTORY / 'sonoscdplayer-final-screen'
    hook.parent.mkdir(parents=True)
    hook.write_bytes(b'\x7fELFold hook')
    hook.chmod(0o755)
    script = hook.parent / 'sonoscdplayer-script'
    script.write_bytes(b'#!/bin/sh\n')
    script.chmod(0o755)
    directory = tmp_path / 'state'
    directory.mkdir(mode=0o700)
    store = TransitionStore(directory)
    old = DisplayPins()
    state = store.prepare(store.initialize(old), replace(old, controller='ssd1351',
                          rotation=90, rst_pin=23, adopt_boot_splash=True),
                          boot_id=str(uuid.uuid4()))
    paths = dict(player_config=player, boot_directory=boot, system_root=root)
    saved = backup.create_snapshot(directory, state, **paths)
    assembler = tmp_path / 'assembler.py'
    assembler.write_text('# mock')

    def run(args, *, cwd, env, check):
        name = Path(args[1]).name
        build = Path(env['BUILD_DIR'])
        if name in ('build_display_splash.py', 'assembler.py'):
            Path(args[-1]).write_bytes(b'new splash')
        elif name == 'boot_config.py':
            Path(args[args.index('--output') + 1]).write_text('candidate firmware\n')
        elif name in ('build_shutdown_renderer.sh', 'build_final_shutdown_hook.sh'):
            build.mkdir(parents=True, exist_ok=True)
            output = ('sonoscdplayer-shutdown-display' if name == 'build_shutdown_renderer.sh'
                      else 'sonoscdplayer-final-shutdown-hook')
            (build / output).write_bytes(b'\x7fELFnew ' + output.encode())
        else:
            raise AssertionError(name)

    stage = staging.stage_transition(directory, state, splash_assembler=assembler, run=run)
    return store, state, paths, saved, stage, renderer, hook, script


def arm(prepared):
    store, state, paths, *_ = prepared
    return activation.arm_for_shutdown(store, state, boot_id=state.boot_id, **paths)


def trial(prepared, armed, boot_id=None):
    store, _, paths, *_ = prepared
    return activation.activate_trial(store, armed, boot_id=boot_id or str(uuid.uuid4()),
                                     now_ns=100, timeout_ns=120, **paths)


def test_arm_keeps_old_runtime_and_disables_only_managed_display_firmware(prepared):
    store, state, paths, saved, stage, renderer, hook, script = prepared
    originals = {p: p.read_bytes() for p in (paths['player_config'], renderer, hook, script,
                                             paths['boot_directory'] / 'display.bin')}
    armed = arm(prepared)
    assert armed.phase == 'armed' and store.load() == armed
    assert {p: p.read_bytes() for p in originals} == originals
    config = (paths['boot_directory'] / 'config.txt').read_text()
    assert 'splash_screen=' not in config and 'gpio=24=' not in config
    assert 'gpio=12=op,dh' in config and 'gpio=13=op,dl' in config
    assert 'dtparam=spi=on' in config
    assert b'splash_screen=display.bin' in (saved / 'boot-config.txt').read_bytes()
    assert (stage / 'boot-config.txt').read_bytes() == b'candidate firmware\n'


def test_same_boot_cannot_activate(prepared):
    armed = arm(prepared)
    with pytest.raises(TransitionError, match='different boot'):
        trial(prepared, armed, armed.boot_id)
    assert prepared[0].load() == armed
    assert prepared[5].read_bytes() == b'\x7fELFold renderer'


def test_new_boot_installs_linux_artifacts_only(prepared):
    store, _, paths, saved, stage, renderer, hook, script = prepared
    pending = trial(prepared, arm(prepared))
    assert pending.phase == 'pending_confirmation' and pending.deadline_ns == 220
    document = tomllib.loads(paths['player_config'].read_text())
    assert document['display']['controller'] == 'ssd1351'
    assert document['display']['rotation'] == 90
    assert document['display']['adopt_boot_splash'] is False
    assert tomllib.loads((stage / 'player.toml').read_text())['display']['adopt_boot_splash'] is True
    assert document['streaming']['max_buffer_mib'] == 32
    assert renderer.read_bytes() == (stage / 'shutdown-display').read_bytes()
    assert renderer.stat().st_mode & 0o777 == 0o755
    assert hook.read_bytes() == (stage / 'hook-sonoscdplayer-final-screen').read_bytes()
    assert script.read_bytes() == b'#!/bin/sh\n'
    assert (paths['boot_directory'] / 'display.bin').read_bytes() == b'old splash'
    assert 'splash_screen=' not in (paths['boot_directory'] / 'config.txt').read_text()
    activation.verify_trial_ready(store, pending, boot_id=pending.boot_id, now_ns=101, **paths)
    assert store.load() == pending
    backup.verify_snapshot(store.directory, pending)
    staging.verify_stage(store.directory, pending)


@pytest.mark.parametrize('artifact', ['player', 'firmware', 'renderer', 'new-hook', 'exitrd'])
def test_changed_installation_refuses_arm(prepared, artifact):
    store, state, paths, _, _, renderer, hook, _ = prepared
    path = {'player': paths['player_config'], 'firmware': paths['boot_directory'] / 'config.txt',
            'renderer': renderer, 'new-hook': hook.parent / 'sonoscdplayer-extra',
            'exitrd': paths['system_root'] / backup.EXITRD}[artifact]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'changed')
    with pytest.raises(TransitionError):
        arm(prepared)
    assert store.load() == state
    assert path.read_bytes() == b'changed'


@pytest.mark.parametrize('line', ['splash_screen=other.bin\n', 'gpio=23=op,dh\n',
                                 'include other.txt\n', boot_config.BEGIN + '\n'])
def test_unknown_firmware_settings_refused(prepared, line):
    state = prepared[1]
    with pytest.raises(TransitionError):
        activation._neutral_config(line.encode(), state)


def test_corrupt_staging_refuses_arm(prepared):
    store, state, _, _, stage, *_ = prepared
    (stage / 'boot-config.txt').write_bytes(b'bad')
    with pytest.raises(TransitionError, match='checksum'):
        arm(prepared)
    assert store.load() == state


def test_missing_firmware_marker_requires_rollback(prepared):
    store = prepared[0]
    armed = arm(prepared)
    (store.directory / ('firmware-ready-' + armed.transition_id)).unlink()
    with pytest.raises(TransitionError, match='incomplete'):
        trial(prepared, armed)
    assert store.load().phase == 'rollback_required'
    assert prepared[5].read_bytes() == b'\x7fELFold renderer'


def test_runtime_changed_after_arm_requires_rollback(prepared):
    armed = arm(prepared)
    prepared[2]['player_config'].write_text('# changed after arm\n')
    with pytest.raises(TransitionError, match='changed'):
        trial(prepared, armed)
    assert prepared[0].load().phase == 'rollback_required'
    assert prepared[5].read_bytes() == b'\x7fELFold renderer'


def test_write_failure_marks_rollback_and_never_publishes_ready(prepared, monkeypatch):
    store, _, _, _, _, renderer, *_ = prepared
    armed = arm(prepared)
    real = activation._replace_existing

    def fail(path, data, previous):
        if path == renderer:
            raise OSError('simulated write failure')
        real(path, data, previous)

    monkeypatch.setattr(activation, '_replace_existing', fail)
    with pytest.raises(OSError, match='simulated'):
        trial(prepared, armed)
    assert store.load().phase == 'rollback_required'
    assert not (store.directory / ('trial-ready-' + armed.transition_id)).exists()


def test_interrupted_trial_not_ready_even_in_same_boot(prepared, monkeypatch):
    store, _, paths, _, stage, renderer, hook, _ = prepared
    armed = arm(prepared)
    boot_id = str(uuid.uuid4())
    real = activation._replace_existing

    def interrupt(path, data, previous):
        if path == renderer:
            raise KeyboardInterrupt('simulated abrupt termination')
        real(path, data, previous)

    monkeypatch.setattr(activation, '_replace_existing', interrupt)
    with pytest.raises(KeyboardInterrupt):
        trial(prepared, armed, boot_id)
    pending = store.load()
    assert pending.phase == 'pending_confirmation'
    with pytest.raises(TransitionError, match='incomplete'):
        activation.verify_trial_ready(store, pending, boot_id=boot_id, now_ns=101, **paths)
    with pytest.raises(TransitionError, match='different boot'):
        trial(prepared, pending)
    assert store.observe_boot(pending, boot_id=str(uuid.uuid4()), now_ns=1,
                              timeout_ns=120).phase == 'rollback_required'
    assert renderer.read_bytes() == b'\x7fELFold renderer'
    assert hook.read_bytes() == (stage / 'hook-sonoscdplayer-final-screen').read_bytes()


def test_readiness_rejects_deadline_and_new_boot(prepared):
    store, _, paths, *_ = prepared
    pending = trial(prepared, arm(prepared))
    for boot_id, now_ns in ((pending.boot_id, 220), (str(uuid.uuid4()), 101)):
        with pytest.raises(TransitionError, match='window'):
            activation.verify_trial_ready(store, pending, boot_id=boot_id, now_ns=now_ns, **paths)
    assert store.load() == pending


def test_readiness_rejects_modified_runtime(prepared):
    store, _, paths, _, _, renderer, *_ = prepared
    pending = trial(prepared, arm(prepared))
    renderer.write_bytes(b'changed after activation')
    with pytest.raises(TransitionError, match='changed'):
        activation.verify_trial_ready(store, pending, boot_id=pending.boot_id, now_ns=101, **paths)


def test_stale_prepared_state_cannot_arm(prepared):
    store, state, *_ = prepared
    store.cancel(state)
    with pytest.raises(TransitionError, match='stale'):
        arm(prepared)
    assert store.load().phase == 'confirmed'


def test_failure_before_firmware_ready_cannot_start_trial(prepared, monkeypatch):
    store, _, _, _, _, renderer, *_ = prepared
    def fail(*args):
        raise OSError('simulated firmware write failure')
    monkeypatch.setattr(activation, '_replace_existing', fail)
    with pytest.raises(OSError, match='simulated'):
        arm(prepared)
    armed = store.load()
    assert armed.phase == 'armed'
    with pytest.raises(TransitionError, match='incomplete'):
        trial(prepared, armed)
    assert store.load().phase == 'rollback_required'
    assert renderer.read_bytes() == b'\x7fELFold renderer'


def test_atomic_replacement_failure_cleans_temporary_file(prepared, monkeypatch):
    store, _, _, _, _, renderer, *_ = prepared
    armed = arm(prepared)
    real = activation.os.replace

    def fail(src, dst, *args, **kwargs):
        if dst == renderer:
            raise OSError('simulated publication failure')
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(activation.os, 'replace', fail)
    with pytest.raises(OSError, match='publication'):
        trial(prepared, armed)
    assert store.load().phase == 'rollback_required'
    assert renderer.read_bytes() == b'\x7fELFold renderer'
    assert not list(renderer.parent.glob('.display-transition-*'))


def test_plain_firmware_without_display_actions_is_unchanged(prepared):
    raw = b'# firmware\ndtparam=spi=on\n'
    assert activation._neutral_config(raw, prepared[1]) == raw


def test_neutral_config_refuses_conflicting_managed_led_pin(prepared):
    state = replace(prepared[1], candidate=replace(prepared[1].candidate, rst_pin=12))
    raw = (boot_config.BEGIN + '\n[all]\ngpio=12=op,dh\n' + boot_config.END + '\n').encode()
    with pytest.raises(TransitionError, match='unexpected managed display GPIO'):
        activation._neutral_config(raw, state)


def test_changed_stage_after_arm_refuses_trial(prepared):
    store, _, _, _, stage, renderer, *_ = prepared
    armed = arm(prepared)
    (stage / 'boot-config.txt').write_bytes(b'changed after arm')
    with pytest.raises(TransitionError, match='checksum'):
        trial(prepared, armed)
    assert store.load().phase == 'rollback_required'
    assert renderer.read_bytes() == b'\x7fELFold renderer'
