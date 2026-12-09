#!/usr/bin/env python3
"""Install reviewed rendered units and polkit rules without implicit activation.

Use render_runtime_units.py first. Existing different files and drop-ins block
installation, except the three obsolete display gate drop-ins from the
pre-release transition prototype. No changes unless --apply.
"""
import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

UNITS = (
    'sonoscdplayer-player.service', 'sonoscdplayer-led.service',
    'sonoscdplayer-oled.service', 'sonoscdplayer-buttons.service',
    'sonoscdplayer-early-power-led.service',
)
WEB = 'sonoscdplayer-web.service'
RULES = ('50-sonoscdplayer-power.rules', '50-sonoscdplayer-network.rules')
SHUTDOWN_UNITS = ('sonoscdplayer-oled-shutdown-sentinel.service',
                  'sonoscdplayer-shutdown-screen.service')
SENSOR = 'apds9306d.service'
TARGET = 'sonoscdplayer.target'
TRANSITION = 'sonoscdplayer-display-transition.service'
ROOT = Path(__file__).resolve().parents[1]
# Exact contents of the retired templates (SIMPLIFY-03). Never remove a
# locally modified override or a different drop-in merely because of its name.
_GATE_HEADER = (b'# Opt-in only; install as a reviewed drop-in before enabling the coordinator.\n'
                b'[Unit]\nConditionPathExists=/run/sonoscdplayer-display-gate/normal-ready\n')
_GATE_SERVICE = _GATE_HEADER + b'\n[Service]\nKillMode=control-group\nSendSIGKILL=yes\n'
_OBSOLETE_GATES = {TARGET: _GATE_HEADER, UNITS[0]: _GATE_SERVICE, WEB: _GATE_SERVICE}


def obsolete_gate_dropins(unit_dir, *, web_only=False):
    """Return exact obsolete overrides; reject modified files and symlinks."""
    paths = []
    for unit, expected in _OBSOLETE_GATES.items():
        if web_only and unit != WEB:
            continue
        directory = unit_dir / (unit + '.d')
        if directory.is_symlink():
            raise ValueError(f'Refusing symlink: {directory}')
        path = directory / '50-display-transition-gate.conf'
        if path.is_symlink():
            raise ValueError(f'Refusing symlink: {path}')
        if not path.exists():
            continue
        if not path.is_file() or path.read_bytes() != expected:
            raise ValueError(f'Modified obsolete display gate requires manual review: {path}')
        paths.append(path)
    return paths


def plan(rendered, unit_dir, polkit_dir, sensor_unit=None, target_unit=None,
         early_led=False, shutdown_units_dir=None, *, web=False, web_only=False):
    """Validate all files before any installation; return (source, target) pairs."""
    if web_only and (web or target_unit is not None or sensor_unit is not None
                     or early_led or shutdown_units_dir is not None):
        raise ValueError('web-only cannot install the target or other components')
    obsolete = set(obsolete_gate_dropins(unit_dir, web_only=web_only))
    files = []
    names = ((WEB,) if web_only else
             UNITS[:4] + ((UNITS[4],) if early_led else ())
             + ((WEB,) if web else ()) + RULES)
    for name in names:
        source = rendered / name
        if source.is_file() and not source.is_symlink():
            files.append((source, (unit_dir if name.endswith('.service') else polkit_dir) / name))
        elif name in UNITS[:4] or (early_led and name == UNITS[4]) or name == WEB:
            raise ValueError(f'Missing required rendered unit: {source}')
    if shutdown_units_dir is not None:
        for name in SHUTDOWN_UNITS:
            source = shutdown_units_dir / name
            if not source.is_file() or source.is_symlink():
                raise ValueError(f'Missing requested shutdown unit: {source}')
            files.append((source, unit_dir / name))
    if target_unit:
        if not target_unit.is_file() or target_unit.is_symlink():
            raise ValueError(f'Missing runtime target: {target_unit}')
        files.append((target_unit, unit_dir / TARGET))
    if sensor_unit:
        if not sensor_unit.is_file() or sensor_unit.is_symlink():
            raise ValueError(f'Missing sensor service: {sensor_unit}')
        files.append((sensor_unit, unit_dir / SENSOR))
    for src, target in files:
        content = src.read_bytes()
        if b'@SONOSCDPLAYER_' in content:
            raise ValueError(f'Unrendered placeholder in {src}')
        if target.is_symlink():
            raise ValueError(f'Refusing symlink: {target}')
        if target.exists() and target.read_bytes() != content:
            raise ValueError(f'Existing file differs (manual migration required): {target}')
        if target.suffix == '.service':
            dropins = target.parent / (target.name + '.d')
            allowed = set(obsolete)
            # Once the supervisor is installed, every known hardware consumer
            # must retain its exact gate, including newly selected optional units.
            gate = dropins / '50-display-transition-gate.conf'
            template = ROOT / 'systemd/display-transition-gate' / dropins.name / gate.name
            supervisor = unit_dir / TRANSITION
            if supervisor.is_file() and not supervisor.is_symlink() and template.is_file():
                if (dropins.is_symlink() or gate.is_symlink() or not gate.is_file() or
                        gate.read_bytes() != template.read_bytes()):
                    raise ValueError(f'Missing or modified managed display gate: {gate}')
                allowed.add(gate)
            if dropins.is_symlink() or (dropins.is_dir() and set(dropins.glob('*.conf')) - allowed):
                raise ValueError(f'Existing drop-ins require review: {dropins}')
    return files


def install_files(files):
    for source, target in files:
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusively create, no replacement of existing files.
        with source.open('rb') as inp:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                with os.fdopen(fd, 'wb') as output:
                    shutil.copyfileobj(inp, output)
            except BaseException:
                target.unlink(missing_ok=True)
                raise
        os.chmod(target, 0o644)
        print(f'Installed {target}')


def check_root_path(path):
    info = path.lstat()
    if (info.st_uid != 0 or info.st_mode & 0o022 or
            not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
        raise ValueError(f'Root-owned, non-writable installation required: {path}')


def check_root_tree(root):
    """The existing installation becomes a root Python import/command tree."""
    for path in (root, *root.parents):
        check_root_path(path)
    for entry in root.iterdir():
        if entry.suffix == '.py' or entry.name in ('__pycache__', 'sonoscdplayer'):
            check_root_path(entry)
            if entry.is_dir():
                raise ValueError(f'Unexpected top-level Python package/cache: {entry}')
    for name in ('src', 'tools', 'systemd'):
        directory = root / name
        if not directory.is_dir():
            raise ValueError(f'Missing installation directory: {directory}')
        check_root_path(directory)
        for current, dirs, files in os.walk(directory):
            for entry in dirs + files:
                check_root_path(Path(current) / entry)


def activation_plan(root, unit_dir, hook, rendered, hardware_units):
    """Validate the complete set before writing any systemd files."""
    gates = root / 'systemd/display-transition-gate'
    supervisor = unit_dir / TRANSITION
    if supervisor.is_symlink() or (supervisor.exists() and
            (not supervisor.is_file() or supervisor.read_bytes() != rendered)):
        raise ValueError(f'Existing supervisor differs: {supervisor}')
    if obsolete_gate_dropins(unit_dir):
        raise ValueError('Remove obsolete player/target gates with ordinary setup first')
    files = []
    for unit in hardware_units:
        relative = Path(unit + '.d/50-display-transition-gate.conf')
        source, target = gates / relative, unit_dir / relative
        if not source.is_file() or source.is_symlink():
            raise ValueError(f'Missing gate template: {source}')
        if target.parent.is_symlink() or target.is_symlink():
            raise ValueError(f'Refusing symlink: {target}')
        if target.parent.exists() and set(target.parent.glob('*.conf')) - {target}:
            raise ValueError(f'Existing drop-ins require review: {target.parent}')
        if target.exists() and (not target.is_file() or target.read_bytes() != source.read_bytes()):
            raise ValueError(f'Existing gate differs: {target}')
        files.append((source, target))
    guarded = gates / 'late-shutdown-hook'
    legacy = root / 'systemd/sonoscdplayer-final-shutdown-hook'
    if (not hook.is_file() or hook.is_symlink() or
            hook.read_bytes() not in (guarded.read_bytes(), legacy.read_bytes())):
        raise ValueError(f'Expected installed project shutdown script: {hook}')
    if set(hook.parent.glob('sonoscdplayer-*')) != {hook}:
        raise ValueError('Additional project shutdown hooks require manual review')
    return files


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_file(path, content, mode):
    """Replace one reviewed file atomically; keep it durable across reboot."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
            os.replace(temporary, path)
            sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def check_installed_units(gate, gate_module, root, unit_dir, python, user, player, interface):
    """Check the existing runtime without changing its running jobs."""
    for unit in (UNITS[0], *gate_module.REQUIRED):
        values = gate._properties(unit)
        if values is None or values['LoadState'] != 'loaded':
            raise ValueError(f'Working installed runtime service required: {unit}')
        details = gate._systemctl('show', '--property=User,WorkingDirectory,ExecStart', unit)
        lines = details.stdout.splitlines()
        interpreter = '/usr/bin/python3' if unit == UNITS[1] else str(python)
        config_flag = ('--display-config ' + str(player) if unit == UNITS[2]
                       else '--config ' + str(interface if unit == UNITS[3] else player))
        if (details.returncode or f'User={user}' not in lines or
                f'WorkingDirectory={root / "src"}' not in lines or
                not any(line.startswith('ExecStart=') and f'path={interpreter} ;' in line
                        and (config_flag + ' ' in line or config_flag + ';' in line)
                        for line in lines)):
            raise ValueError(f'Installed service uses a different program/user/venv: {unit}')
    target_status = gate._systemctl('is-enabled', TARGET)
    if target_status.returncode or target_status.stdout.strip() != 'enabled':
        raise ValueError('Enable the ordinary runtime target before activation')
    for unit in gate_module.UNITS:
        values = gate._properties(unit)
        if values is None:
            continue
        if unit == 'sonoscdplayer-exitrd.service':
            raise ValueError('Disable experimental exitrd before activation')
        expected = str(unit_dir / (unit + '.d/50-display-transition-gate.conf'))
        if (values.get('NeedDaemonReload') != 'no' or
                set(values.get('DropInPaths', '').split()) - {expected}):
            raise ValueError(f'Unreviewed or stale loaded drop-ins: {unit}; review, run systemctl daemon-reload and retry')


def activation_state(store, pins, unit_dir, files, hook, root):
    """Read without creating a state or lock file during preview."""
    if os.path.lexists(store.directory):
        fd = os.open(store.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            store._private(fd, directory=True)
            state = store._read(fd)
        finally:
            os.close(fd)
        if state is not None:
            if state.phase != 'confirmed' or state.confirmed != pins:
                raise ValueError('Existing display state must be confirmed and match player.toml')
            return state
        # A failure before the initial state write may have left only locks.
        if any(path.name not in ('runtime.lock', 'transition.lock')
               for path in store.directory.iterdir()):
            raise ValueError('Incomplete display state requires manual recovery')
    if ((unit_dir / TRANSITION).exists() or any(target.exists() for _, target in files) or
            hook.read_bytes() == (root / 'systemd/display-transition-gate/late-shutdown-hook').read_bytes()):
        raise ValueError('Installed transition files without state require manual recovery')
    return None


def install_activation(root, unit_dir, hook, rendered, hardware_units, store,
                       player, runtime, gate, permit_name, load_pins, state, *, run=subprocess.run):
    """Initialize and enable without stopping or starting a running service."""
    if state is None:
        runtime.initialize_confirmed(store, player)
    with runtime.runtime_lock(store):
        current = store.load()
        if current is None or current.phase != 'confirmed' or current.confirmed != load_pins(player):
            raise ValueError('Display configuration changed during activation')
        sync_directory(store.directory.parent)
        files = activation_plan(root, unit_dir, hook, rendered, hardware_units)
        # The current display has been verified by the administrator. Keep the
        # current boot permitted; /run is cleared at the next boot.
        gate.directory.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(gate.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            store._private(fd, directory=True)
            permit = os.open(permit_name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                             0o600, dir_fd=fd)
            try:
                store._private(permit)
            finally:
                os.close(permit)
        finally:
            os.close(fd)
        # Enable before installing any gates. A successful enable must be
        # durable before writing the drop-ins that depend on the supervisor.
        publish_file(unit_dir / TRANSITION, rendered, 0o644)
        run(['/usr/bin/systemctl', '--no-reload', 'enable', TRANSITION], check=True)
        wants = unit_dir / 'multi-user.target.wants'
        link = wants / TRANSITION
        if not link.is_symlink() or link.resolve() != (unit_dir / TRANSITION).resolve():
            raise ValueError('Supervisor enablement did not create the expected boot link')
        sync_directory(wants)
        sync_directory(unit_dir)
        for source, target in files:
            target.parent.mkdir(parents=True, exist_ok=True)
            publish_file(target, source.read_bytes(), 0o644)
        sync_directory(unit_dir)
        publish_file(hook, (root / 'systemd/display-transition-gate/late-shutdown-hook').read_bytes(), 0o755)
        run(['/usr/bin/systemctl', 'daemon-reload'], check=True)


def activate_display_transition(argv):
    """Explicit upgrade of an already working installation, effective next boot."""
    import pwd
    import tomllib

    parser = argparse.ArgumentParser(description=activate_display_transition.__doc__)
    parser.add_argument('--service-user', required=True)
    parser.add_argument('--venv', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--dry-run', action='store_true')
    mode.add_argument('--apply', action='store_true')
    parser.add_argument('--confirm-working-display', action='store_true')
    args = parser.parse_args(argv)
    if args.apply and not args.confirm_working_display:
        parser.error('--apply requires --confirm-working-display')
    if os.geteuid() != 0:
        parser.error('Run the activation preview or apply as root')
    try:
        check_root_tree(ROOT)
        # Only the already installed, administrator-owned program is used.
        sys.path.insert(0, str(ROOT))
        sys.path.insert(0, str(ROOT / 'src'))
        from tools import display_transition_runtime as runtime
        from tools import display_service_gate as gate_module
        from tools.render_runtime_units import render_display_transition
        from sonoscdplayer.system import config_paths
        from sonoscdplayer.hardware.displays.pins import load_display_pins

        account = pwd.getpwnam(args.service_user)
        if account.pw_uid == 0 or account.pw_gid == 0 or 0 in os.getgrouplist(args.service_user, account.pw_gid):
            raise ValueError('Service account must not have root credentials')
        python = args.venv / 'bin/python'
        if not args.venv.is_absolute() or not os.access(python, os.X_OK):
            raise ValueError('Existing absolute virtual environment required')
        player = config_paths.player_config()
        interface = config_paths.interface_config()
        for config in (player, interface):
            if not config.is_absolute() or not config.is_file():
                raise ValueError(f'Existing absolute configuration required: {config}')
            for path in (config, *config.parents):
                check_root_path(path)
        pins = load_display_pins(player)
        service = tomllib.loads(player.read_text()).get('service', {})
        if not isinstance(service, dict) or service.get('experimental_safe_screen', False) is not False:
            raise ValueError('Disable experimental exitrd before activation')
        if any(os.path.lexists(path) for path in (
                '/usr/local/libexec/sonoscdplayer-exitrd/shutdown', '/run/initramfs/shutdown',
                '/etc/systemd/system/sonoscdplayer-exitrd.service')):
            raise ValueError('Disable experimental exitrd before activation')
        renderer = Path('/usr/local/libexec/sonoscdplayer-shutdown-display')
        if not os.access(renderer, os.X_OK):
            raise ValueError('Install the shutdown renderer with ordinary setup first')
        runtime._trusted_file(renderer)
        metadata = subprocess.run([str(renderer), 'swap_wait', '--dry-run'],
                                  capture_output=True, text=True, timeout=5, check=True)
        if not runtime.matches_swap_metadata(metadata.stdout, pins, runtime.backend_for(pins.controller)):
            raise ValueError('Installed shutdown renderer does not match display; refresh screens first')
        if not Path('/boot/firmware/config.txt').is_file():
            raise ValueError('Existing boot configuration required')
        unit_dir = Path('/etc/systemd/system')
        hook = Path('/usr/lib/systemd/system-shutdown/sonoscdplayer-final-screen')
        rendered = render_display_transition(ROOT / 'systemd', checkout=str(ROOT / 'src'),
                                             python_venv=str(python), user=args.service_user).encode()
        gate = gate_module.ServiceGate()
        hardware_units = tuple(unit for unit in gate_module.UNITS
                               if unit != 'sonoscdplayer-exitrd.service')
        files = activation_plan(ROOT, unit_dir, hook, rendered, hardware_units)
        check_installed_units(gate, gate_module, ROOT, unit_dir, python, args.service_user,
                              player, interface)
        store = runtime.TransitionStore(runtime.STATE_DIRECTORY)
        state = activation_state(store, pins, unit_dir, files, hook, ROOT)
        print('Activate display transition for the next boot; no services restarted.')
        for _, target in files:
            print(f'Gate: {target}')
        print(f'Supervisor: {unit_dir / TRANSITION}; hook: {hook}')
        if not args.apply:
            print('Preview only; no changes made.')
            return 0
        install_activation(ROOT, unit_dir, hook, rendered, hardware_units, store,
                           player, runtime, gate, gate_module.PERMIT,
                           load_display_pins, state)
        print('Display transition enabled for next boot. No reboot requested.')
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == '--activate-display-transition':
        return activate_display_transition(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rendered-dir', type=Path, required=True)
    parser.add_argument('--sensor-unit', type=Path)
    parser.add_argument('--target-unit', type=Path,
                        help='Required for a complete runtime installation')
    parser.add_argument('--web', action='store_true',
                        help='Include the local web service in the runtime installation')
    parser.add_argument('--web-only', action='store_true',
                        help='Install only the web service on an existing system')
    parser.add_argument('--early-led', action='store_true', help='Install rendered early LED unit')
    parser.add_argument('--shutdown-units-dir', type=Path,
                        help='Explicitly install both optional SSD1327 shutdown services')
    parser.add_argument('--unit-dir', type=Path, default=Path('/etc/systemd/system'))
    parser.add_argument('--polkit-dir', type=Path, default=Path('/etc/polkit-1/rules.d'))
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--enable', action='store_true', help='Enable units for next boot (no start)')
    parser.add_argument('--start', action='store_true', help='Start units now (explicit opt-in)')
    args = parser.parse_args(argv)
    if (args.enable or args.start) and not args.apply:
        parser.error('--enable and --start require --apply')
    if not args.web_only and args.target_unit is None:
        parser.error('--target-unit is required except with --web-only')
    try:
        files = plan(args.rendered_dir, args.unit_dir, args.polkit_dir,
                     args.sensor_unit, args.target_unit, args.early_led,
                     args.shutdown_units_dir, web=args.web, web_only=args.web_only)
        obsolete = obsolete_gate_dropins(args.unit_dir, web_only=args.web_only)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for _, target in files:
        print(f'{"Keep" if target.exists() else "Would install"}: {target}')
    for path in obsolete:
        print(f'Would remove obsolete display gate: {path}')
    if not args.apply:
        print('Preview only; no changes made.')
        return 0
    if os.geteuid() != 0:
        parser.error('--apply requires root')
    if args.early_led:
        # The early boot process runs as root. Never execute a helper from
        # a user-writable development checkout or installation directory.
        helper = Path('/opt/sonoscdplayer/tools/early_power_led.py')
        try:
            for path in (helper, *helper.parents):
                check_root_path(path)
            if not helper.is_file():
                raise ValueError(f'Missing early LED helper: {helper}')
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    install_files(files)
    # Recheck the entire removal set before changing any override. The setup
    # is an explicit administrator operation, not a background migration.
    try:
        if obsolete_gate_dropins(args.unit_dir, web_only=args.web_only) != obsolete:
            raise ValueError('Obsolete display gates changed during installation')
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for path in obsolete:
        path.unlink()
        print(f'Removed obsolete display gate: {path}')
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    services = [WEB] if args.web_only else [TARGET]
    if args.web:
        services.append(WEB)
    if args.sensor_unit:
        services.append(SENSOR)
    if args.early_led:
        services.append(UNITS[4])
    if args.shutdown_units_dir:
        services.extend(SHUTDOWN_UNITS)
    if args.enable:
        subprocess.run(['systemctl', 'enable', *services], check=True)
    if args.start:
        subprocess.run(['systemctl', 'start', *services], check=True)
    print('Installation completed. No reboot requested.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
