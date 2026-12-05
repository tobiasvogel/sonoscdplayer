#!/usr/bin/env python3
"""Stage a reviewed, administrator-owned display transition code bundle.

Preview is read-only. Apply publishes only the private deployment tree; it
never installs systemd units, creates a permit, runs project code, provisions
Python dependencies, or changes the live player. Run this installer itself
from a reviewed administrator-controlled location, not an untrusted checkout.
The source must be a reviewed clean export, not a development working tree.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

DESTINATION = Path('/opt/sonoscdplayer-admin')
TREES = ('src', 'tools', 'systemd/display-transition-gate')
REQUIRED = (
    'tools/display_transition_runtime.py', 'tools/display_trial_process.py',
    'tools/display_service_gate.py', 'tools/coordinate_display_transition.py',
    'tools/stage_display_transition.py', 'tools/build_shutdown_renderer.sh',
    'tools/build_final_shutdown_hook.sh',
    'src/sonoscdplayer/hardware/displays/transition.py',
    'src/native/shutdown/display_shutdown.c',
    'systemd/display-transition-gate/sonoscdplayer-display-transition.service',
    'systemd/display-transition-gate/late-shutdown-hook',
    'systemd/display-transition-gate/sonoscdplayer-oled.service.d/50-display-transition-gate.conf',
)
MAX_FILE = 32 * 1024 * 1024
MAX_TOTAL = 128 * 1024 * 1024
MAX_FILES = 4096
MANIFEST = 'deployment-manifest.json'


@dataclass(frozen=True)
class Entry:
    name: str
    data: bytes
    mode: int


def _trusted(info):
    if info.st_uid != 0 or info.st_mode & 0o7022:
        raise ValueError('administrator-owned, non-writable-by-others source required')


def _ancestors(path, *, trusted):
    """Reject symlinks and, on apply, mutable ancestor directories."""
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('absolute paths without parent traversal required')
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('not a real directory: ' + str(part))
        if trusted:
            _trusted(info)


def _read(path, *, trusted):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                before.st_size > MAX_FILE or before.st_mode & 0o7000):
            raise ValueError('unsafe or oversized bundle file: ' + str(path))
        if trusted:
            _trusted(before)
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(MAX_FILE + 1)
        after = os.fstat(fd)
        if (len(data) != before.st_size or len(data) > MAX_FILE or
                (before.st_mtime_ns, before.st_ctime_ns, before.st_size) !=
                (after.st_mtime_ns, after.st_ctime_ns, after.st_size)):
            raise ValueError('bundle file changed during read: ' + str(path))
        return data, 0o755 if before.st_mode & 0o111 else 0o644
    finally:
        os.close(fd)


def plan(source, *, trusted=False):
    """Read the reviewed export into a bounded, deterministic immutable plan."""
    source = Path(source)
    _ancestors(source, trusted=trusted)
    entries = []
    total = 0

    def walk(directory):
        nonlocal total
        _ancestors(directory, trusted=trusted)
        for path in sorted(directory.iterdir()):
            info = path.lstat()
            if path.name in ('__pycache__', '.git', '.venv', 'venv') or path.suffix in ('.pyc', '.pyo'):
                raise ValueError('use a clean reviewed export: ' + str(path))
            if stat.S_ISDIR(info.st_mode):
                walk(path)
            elif stat.S_ISREG(info.st_mode):
                data, mode = _read(path, trusted=trusted)
                total += len(data)
                entries.append(Entry(path.relative_to(source).as_posix(), data, mode))
                if total > MAX_TOTAL or len(entries) > MAX_FILES:
                    raise ValueError('deployment bundle exceeds limits')
            else:
                raise ValueError('unsupported bundle entry: ' + str(path))

    for tree in TREES:
        walk(source / tree)
    names = {entry.name for entry in entries}
    if not set(REQUIRED) <= names:
        raise ValueError('incomplete display transition export: ' +
                         ', '.join(sorted(set(REQUIRED) - names)))
    return tuple(sorted(entries, key=lambda entry: entry.name))


def manifest(entries):
    files = [{'path': entry.name, 'size': len(entry.data), 'mode': entry.mode,
              'sha256': hashlib.sha256(entry.data).hexdigest()} for entry in entries]
    return (json.dumps({'version': 1, 'files': files}, sort_keys=True, indent=2) + '\n').encode()


def digest(entries):
    return hashlib.sha256(manifest(entries)).hexdigest()


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path, data, mode):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def install(source, destination, expected_digest):
    """Publish once, from a trusted export matching the reviewed preview.

    No update/overwrite path exists. The destination parent must already be
    administrator-controlled. Cooperating installs serialize on that parent.
    Other administrator actions must not race publication.
    """
    if os.geteuid() != 0:
        raise PermissionError('apply requires root')
    destination = Path(destination)
    if not destination.is_absolute() or destination.name in ('', '.', '..'):
        raise ValueError('invalid destination')
    _ancestors(destination.parent, trusted=True)
    entries = plan(source, trusted=True)
    if digest(entries) != expected_digest:
        raise ValueError('bundle differs from reviewed preview')
    parent_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(parent_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(destination):
            raise FileExistsError('existing deployment requires explicit migration')
        work = Path(tempfile.mkdtemp(prefix='.display-admin-', dir=destination.parent))
        try:
            for entry in entries:
                target = work / entry.name
                target.parent.mkdir(parents=True, exist_ok=True)
                _write(target, entry.data, entry.mode)
            _write(work / MANIFEST, manifest(entries), 0o600)
            # Make directory modes independent of the invoking shell's umask.
            # The private top-level tree remains 0700 throughout.
            directories = [path for path in work.rglob('*') if path.is_dir()]
            for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
                directory.chmod(0o755)
                _sync_dir(directory)
            work.chmod(0o700)
            if (plan(work, trusted=True) != entries or
                    _read(work / MANIFEST, trusted=True)[0] != manifest(entries)):
                raise ValueError('staged deployment failed read-back verification')
            _sync_dir(work)
            if os.path.lexists(destination):
                raise FileExistsError('deployment appeared during installation')
            os.rename(work, destination)
            os.fsync(parent_fd)
        finally:
            if work.exists():
                shutil.rmtree(work)
    finally:
        os.close(parent_fd)
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True,
                        help='reviewed clean export (absolute path)')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-digest', help='SHA-256 from the reviewed preview')
    args = parser.parse_args(argv)
    if args.apply != bool(args.expected_digest):
        parser.error('--apply and --expected-digest must be supplied together')
    try:
        if args.apply:
            install(args.source, DESTINATION, args.expected_digest)
            print('Deployment staged; interpreter and systemd integration not installed.')
        else:
            entries = plan(args.source)
            print(f'Would stage {len(entries)} files at {DESTINATION}')
            print(f'Bundle SHA-256: {digest(entries)}')
            print('Preview only; no files or services changed.')
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
