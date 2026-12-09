"""Connect the configuration wizard to the existing cold display coordinator."""
from dataclasses import asdict
from pathlib import Path
import os
import subprocess
import tomllib

from tools import display_preflight


def switch(runtime, expected_raw, interface_path, candidate, *, lock, busy_reason,
           confirm, splash_assembler=None, out=print):
    """Prepare under the runtime lock; arm only after explicit confirmation.

    The coordinator remains the sole writer of transition artifacts. A failure
    after arming must not be treated as a cancellable preparation.
    """
    coordinator = runtime.coordinator
    store = runtime.store
    with lock(store):
        player = Path(coordinator.paths['player_config'])
        if player.read_text(encoding='utf-8') != expected_raw:
            raise ValueError('Player configuration changed; reopen the wizard')
        state = store.load()
        if state is None or state.phase != 'confirmed':
            raise ValueError('A confirmed display is required; finish any open transition first')
        coordinator._check_confirmed(state)
        if not any(getattr(state.confirmed, key) != getattr(candidate, key) for key in (
                'controller', 'interface', 'spi_bus', 'spi_device', 'dc_pin', 'rst_pin')):
            raise ValueError('Cold display switching requires a hardware change')
        runtime._verify_shutdown_environment()
        runtime._verify_dropins()
        reason = busy_reason()
        if reason:
            raise ValueError('Stop playback before changing the display: ' + reason)
        interface_raw = Path(interface_path).read_bytes()
        interface = tomllib.loads(interface_raw.decode('utf-8'))
        lines = display_preflight.preflight_lines(tomllib.loads(expected_raw), interface,
                                                 candidate.controller,
                                                 proposed_display=asdict(candidate))
        for line in lines:
            out(line)
        if any(line.startswith(('  CONFLICT:', '  UNKNOWN:')) for line in lines):
            raise ValueError('Resolve display pin conflicts and incomplete assignments first')
        try:
            prepared = coordinator.prepare(state, candidate, splash_assembler=splash_assembler)
        except Exception:
            current = store.load()
            if current is not None and current.phase == 'prepared' and current.confirmed == state.confirmed and current.candidate == candidate:
                coordinator.cancel(current)
            raise
        out('Display artifacts prepared. The old display must remain connected until power is off.')
        try:
            accepted = confirm() is True
            reason = busy_reason() if accepted else None
        except (EOFError, KeyboardInterrupt):
            accepted, reason = False, None
        if accepted and not reason and (player.read_text(encoding='utf-8') != expected_raw or
                                       Path(interface_path).read_bytes() != interface_raw):
            reason = 'Configuration changed while awaiting confirmation'
        if not accepted or reason:
            coordinator.cancel(prepared)
            if reason:
                raise ValueError('Cannot arm display change: ' + reason)
            out('Display change cancelled; installed configuration unchanged.')
            return 0
        # Keep the same runtime lock across confirmation and arming.
        runtime._arm_locked(prepared)
    out('Shutdown requested. Disconnect power before exchanging the display.')
    return 0


def apply_from_wizard(root, player, interface, raw, changes, *, read=input, out=print):
    """Use only the installed configuration and the existing root supervisor."""
    from tools import display_transition_runtime as runtime
    from tools import config_swap
    from tools.install_runtime_services import check_root_tree, check_root_path
    from sonoscdplayer.hardware.displays.pins import DisplayPins
    from sonoscdplayer.system import config_paths

    if os.geteuid() != 0:
        raise ValueError('Display switching requires root')
    if any(section != 'display' for section, _ in changes):
        raise ValueError('Apply display changes separately from other settings')
    if (player != config_paths.player_config() or interface != config_paths.interface_config()):
        raise ValueError('Display switching requires the installed player and interface configuration')
    check_root_tree(root)
    for config in (player, interface):
        for path in (config, *config.parents):
            check_root_path(path)
    if not runtime.STATE_DIRECTORY.is_dir():
        raise ValueError('Activate display transition support with setup first')
    gate = runtime.services.ServiceGate()
    enabled = gate._systemctl('is-enabled', 'sonoscdplayer-display-transition.service')
    if enabled.returncode or enabled.stdout.strip() != 'enabled':
        raise ValueError('Activate display transition support with setup first')
    permit = gate.directory / runtime.services.PERMIT
    check_root_path(gate.directory)
    check_root_path(permit)
    if not permit.is_file():
        raise ValueError('Display runtime is not ready')
    values = asdict(DisplayPins(**tomllib.loads(raw).get('display', {})))
    values.update({key: value for (_, key), value in changes.items()})
    candidate = DisplayPins(**values)
    store = runtime.TransitionStore(runtime.STATE_DIRECTORY)
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    coordinator = runtime.DisplayCoordinator(store, boot_id=boot_id, player_config=player,
        boot_directory=Path('/boot/firmware'), system_root=Path('/'))
    trial = runtime.TrialProcess(store, boot_id=boot_id, player_config=player,
                                 interface_config=interface)
    adapter = runtime.RuntimeCoordinator(coordinator, gate, trial)
    assembler = root / 'build/raspberrypi-utils-5e9e2da862917107d5819be4a8903d9560595b9e/splashasm/splash_assembler.py'
    if assembler.is_file():
        for path in (assembler, *assembler.parents):
            check_root_path(path)
        for current, dirs, files in os.walk(assembler.parent):
            for entry in dirs + files:
                check_root_path(Path(current) / entry)
    else:
        assembler = None
    def idle():
        return config_swap.busy_reason(lambda: config_swap.player_state(config_swap.DEFAULT_SOCKET))
    try:
        return switch(adapter, raw, interface, candidate, lock=runtime.runtime_lock,
                      busy_reason=idle, splash_assembler=assembler, out=out,
                      confirm=lambda: read('Type SWITCH to shut down for the display change: ').strip() == 'SWITCH')
    except subprocess.SubprocessError as exc:
        raise ValueError('Display preparation or shutdown command failed') from exc
