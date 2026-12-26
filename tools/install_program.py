#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Install the software tree independently of the release or Git checkout.

The same file selection can be used by release packaging. This first-install
helper never upgrades or merges an existing installation.
"""
import argparse
import os
from pathlib import Path
import shutil
import stat
import tempfile

INSTALL_ROOT = Path('/opt/sonoscdplayer')
DIRECTORIES = ('src', 'tools', 'scripts', 'systemd', 'config')
REQUIRED_FILES = ('requirements.txt', 'VERSION', 'LICENSE')
OPTIONAL_FILES = ('README.md', 'CHANGELOG.md')
REQUIRED_ENTRIES = (
    'scripts/setup.sh', 'scripts/packages.lst', 'tools/install_program.py',
    'tools/setup_preflight.py', 'tools/install_config.py',
    'tools/setup_runtime_access.py', 'tools/early_power_led.py',
    'tools/configure.py', 'tools/configure_hardware.py', 'tools/display_preflight.py',
    'tools/render_runtime_units.py', 'tools/install_runtime_services.py',
    'src/sonoscdplayer/player/service.py', 'systemd/sonoscdplayer.target',
    'config/player.example.toml', 'config/interface.example.toml',
    'config/ui.example.toml',
)
EXCLUDED = {'.git', '.gitignore', '.venv', 'venv', '__pycache__',
            '.pytest_cache', '.mypy_cache', '.ruff_cache', 'build',
            '.DS_Store', '.idea', '.vscode', '.history'}
NATIVE_OUTPUTS = {Path('src/native/apds9306/service') / name
                  for name in ('apds9306', 'apds9306d')}
NATIVE_OUTPUTS.add(Path('src/native/apds9306/apds9306'))


def program_files(source):
    """Return relative regular-file paths; do not include local configuration."""
    source = Path(source)
    files = []
    for directory_name in DIRECTORIES:
        directory = source / directory_name
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f'Missing or invalid software directory: {directory_name}')
        for current, directory_names, names in os.walk(directory, onerror=lambda exc: _raise(exc)):
            directory_names[:] = sorted(name for name in directory_names if name not in EXCLUDED)
            for name in directory_names:
                if (Path(current) / name).is_symlink():
                    raise ValueError(f'Symlink in software tree: {Path(current) / name}')
            for name in sorted(names):
                relative = (Path(current) / name).relative_to(source)
                if (name in EXCLUDED or name.startswith('.env') or
                        name.endswith(('.pyc', '.pyo', '.o', '.so', '.log', '.swp',
                                       '.wav', '.pcm', '.raw', '.zip', '.xcf')) or
                        relative in NATIVE_OUTPUTS):
                    continue
                if directory_name == 'config' and not name.endswith('.example.toml'):
                    continue
                if name in ('player.toml', 'interface.toml', 'ui.toml',
                            'config-local.toml', 'config.local.toml') or (
                        name.startswith('config-') and name.endswith('.toml')):
                    continue
                files.append(relative)
    for name in REQUIRED_FILES + OPTIONAL_FILES:
        if name in REQUIRED_FILES or os.path.lexists(source / name):
            files.append(Path(name))
    missing = set(map(Path, REQUIRED_ENTRIES)) - set(files)
    if missing:
        raise ValueError('Missing software files: ' + ', '.join(map(str, sorted(missing))))
    for relative in files:
        if not stat.S_ISREG((source / relative).lstat().st_mode):
            raise ValueError(f'Not a regular software file: {relative}')
    return sorted(files)


def _raise(exc):
    raise exc


def check_root_directory(path):
    file_status = path.lstat()
    if (not stat.S_ISDIR(file_status.st_mode) or file_status.st_uid != 0
            or file_status.st_mode & 0o022):
        raise ValueError(f'Root-owned non-writable directory required: {path}')


def install_program(source, destination=INSTALL_ROOT, *, apply=False):
    source, destination = Path(source).resolve(), Path(destination)
    if (not destination.is_absolute() or '..' in destination.parts or
            destination.is_symlink()):
        raise ValueError('Installation destination must be an absolute non-symlink path')
    if source == destination:
        # Re-running ordinary setup from the installed program is supported.
        for path in (destination, *destination.parents):
            check_root_directory(path)
        for relative in program_files(source):
            file_status = (source / relative).lstat()
            if file_status.st_uid != 0 or file_status.st_mode & 0o022:
                raise ValueError(f'Root-owned non-writable software required: {relative}')
        for name in DIRECTORIES:
            for current, directory_names, names in os.walk(source / name):
                check_root_directory(Path(current))
                for entry in directory_names + names:
                    path = Path(current) / entry
                    file_status = path.lstat()
                    if (file_status.st_uid != 0 or file_status.st_mode & 0o022 or
                            not (stat.S_ISDIR(file_status.st_mode)
                                 or stat.S_ISREG(file_status.st_mode))):
                        raise ValueError(f'Root-owned non-writable software required: {path}')
        return f'Using installed program at {destination}'
    if os.path.lexists(destination):
        raise ValueError(f'Installation already exists at {destination}; '
                         'update it with scripts/update.sh from the new software')
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError('Source and destination must be separate trees')
    files = program_files(source)
    for path in destination.parents:
        check_root_directory(path)
    if not apply:
        return f'Would install {len(files)} software files at {destination}'
    if os.geteuid() != 0:
        raise ValueError('Program installation requires root')
    with tempfile.TemporaryDirectory(prefix='.sonoscdplayer-', dir=destination.parent) as temporary:
        staging = Path(temporary) / 'program'
        staging.mkdir(mode=0o755)
        for name in DIRECTORIES:
            (staging / name).mkdir(mode=0o755)
        for relative in files:
            original, staged_path = source / relative, staging / relative
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, staged_path)
            os.chown(staged_path, 0, 0)
            staged_path.chmod(0o755 if original.stat().st_mode & 0o111 else 0o644)
        for current, _, _ in os.walk(staging):
            os.chown(current, 0, 0)
            Path(current).chmod(0o755)
        # The administrator serializes first installation; no update/merge.
        if os.path.lexists(destination):
            raise ValueError(f'Installation already exists at {destination}')
        staging.rename(destination)
    return f'Installed {len(files)} software files at {destination}'


# Kept from the previous program tree on update: the Python environment and
# build output (splash assembler, compiled helpers). Everything else is replaced.
PRESERVED = ('.venv', 'build')


def update_program(source, destination=INSTALL_ROOT, *, apply=False):
    """Replace an installed program tree with the software in ``source``.

    Only for trees installed by setup from a release; a Git checkout is
    updated with git itself. The new tree is staged next to the old one,
    the Python environment and build output are moved over, then the two
    trees are swapped; on failure the old tree is put back.
    """
    source, destination = Path(source).resolve(), Path(destination)
    if (not destination.is_absolute() or '..' in destination.parts or
            destination.is_symlink() or not destination.is_dir()):
        raise ValueError(f'No installation at {destination}')
    if source == destination:
        raise ValueError('Run the update from the new software, not from the installation')
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError('Source and destination must be separate trees')
    if os.path.lexists(destination / '.git'):
        raise ValueError(f'{destination} is a Git checkout: update it with git pull, '
                         f'then run {destination}/scripts/update.sh')
    if not (destination / 'src/sonoscdplayer/player/service.py').is_file():
        raise ValueError(f'{destination} was not installed by setup; install it anew')
    for path in (destination, *destination.parents):
        check_root_directory(path)
    files = program_files(source)
    if not apply:
        return f'Would replace the program at {destination} with {len(files)} software files'
    if os.geteuid() != 0:
        raise ValueError('Program update requires root')
    with tempfile.TemporaryDirectory(prefix='.sonoscdplayer-', dir=destination.parent) as temporary:
        staging, previous = Path(temporary) / 'program', Path(temporary) / 'previous'
        staging.mkdir(mode=0o755)
        for relative in files:
            original, staged_path = source / relative, staging / relative
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, staged_path)
            os.chown(staged_path, 0, 0)
            staged_path.chmod(0o755 if original.stat().st_mode & 0o111 else 0o644)
        for current, _, _ in os.walk(staging):
            os.chown(current, 0, 0)
            Path(current).chmod(0o755)
        moved = []
        try:
            for name in PRESERVED:
                if os.path.lexists(destination / name):
                    (destination / name).rename(staging / name)
                    moved.append(name)
            destination.rename(previous)
            staging.rename(destination)
        except BaseException:
            # Put the old tree and its environment back as they were.
            if not os.path.lexists(destination) and os.path.lexists(previous):
                previous.rename(destination)
            for name in moved:
                if os.path.lexists(staging / name):
                    (staging / name).rename(destination / name)
            raise
    return f'Replaced the program at {destination} with {len(files)} software files'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--update', action='store_true',
                        help='replace an existing installation (keeps .venv and build/)')
    parser.add_argument('--destination', type=Path, default=INSTALL_ROOT, help=argparse.SUPPRESS)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.update:
            print(update_program(args.source, args.destination, apply=args.apply))
            return 0
        print(install_program(args.source, apply=args.apply))
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Program installation: {exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
