"""Offline migration plan for reviewed shutdown artifacts.

No live writes or execution of installed binaries. The caller supplies a fresh
reviewed renderer and its dry-run record from the same build. The record is a
consistency check, not proof of binary identity. A future installer must verify
that identity and recheck all original files before publishing the plan.
"""
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import stat

from tools.native_display_metadata import matches_swap_metadata

RENDERER = 'usr/local/libexec/sonoscdplayer-shutdown-display'
HOOK_DIR = 'usr/lib/systemd/system-shutdown'
EXITRD_PATHS = ('usr/local/libexec/sonoscdplayer-exitrd/shutdown',
                'run/initramfs/shutdown',
                'etc/systemd/system/sonoscdplayer-exitrd.service')
MAX_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class Artifact:
    data: bytes
    mode: int
    uid: int
    gid: int

    @property
    def digest(self):
        return sha256(self.data).hexdigest()


@dataclass(frozen=True)
class Change:
    path: str
    original: Artifact | None
    replacement: bytes


def _read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                before.st_size > MAX_BYTES or before.st_mode & 0o7022):
            raise ValueError('unsafe shutdown artifact: ' + str(path))
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(MAX_BYTES + 1)
        after = os.fstat(fd)
        if (len(data) != before.st_size or len(data) > MAX_BYTES or
                (before.st_ctime_ns, before.st_mtime_ns, before.st_size) !=
                (after.st_ctime_ns, after.st_mtime_ns, after.st_size)):
            raise ValueError('shutdown artifact changed while reading')
        return Artifact(data, stat.S_IMODE(before.st_mode), before.st_uid, before.st_gid)
    finally:
        os.close(fd)


def _inventory(root):
    if any(os.path.lexists(root / name) for name in EXITRD_PATHS):
        raise ValueError('experimental exitrd requires separate migration')
    directory = root / HOOK_DIR
    hooks = []
    if os.path.lexists(directory):
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise ValueError('invalid shutdown hook directory')
        hooks = sorted(directory.glob('sonoscdplayer-*'))
    if len(hooks) > 1:
        raise ValueError('multiple project shutdown hooks require manual review')
    renderer = root / RENDERER
    paths = ([renderer] if os.path.lexists(renderer) else []) + hooks
    return {path.relative_to(root).as_posix(): _read(path) for path in paths}


def plan_migration(root, *, renderer, dry_run, config, spec, guarded_hook,
                   reviewed_originals):
    """Return immutable original/replacement pairs without changing any files.

    reviewed_originals maps relative paths to explicitly reviewed SHA-256
    digests. ELF magic alone cannot establish that an old program is genuine.
    The guarded hook is supplied from the trusted deployment bundle. No hook
    is added if none existed. Disabled hooks require manual review rather
    than silently re-enabling them. No deployment/activation API is provided.
    """
    root = Path(root)
    if not isinstance(renderer, bytes) or not renderer.startswith(b'\x7fELF') or len(renderer) > MAX_BYTES:
        raise ValueError('invalid replacement renderer')
    if not matches_swap_metadata(dry_run, config, spec):
        raise ValueError('replacement renderer metadata differs')
    if not isinstance(guarded_hook, bytes) or not guarded_hook.startswith(b'#!/bin/sh\n') or len(guarded_hook) > 65536:
        raise ValueError('invalid reviewed guarded hook')
    originals = _inventory(root)
    changes = []
    for path, original in originals.items():
        if original.uid != os.geteuid() or not original.mode & 0o100:
            raise ValueError('shutdown artifact ownership or mode requires review: ' + path)
        replacement = renderer if path == RENDERER else guarded_hook
        if original.data == replacement:
            continue
        if reviewed_originals.get(path) != original.digest:
            raise ValueError('unreviewed original shutdown artifact: ' + path)
        if path == RENDERER and not original.data.startswith(b'\x7fELF'):
            raise ValueError('unexpected original renderer format')
        if path != RENDERER and not original.data.startswith((b'\x7fELF', b'#!/bin/sh\n')):
            raise ValueError('unexpected original hook format')
        changes.append(Change(path, original, replacement))
    if RENDERER not in originals:
        # The forward swap requires a renderer, even on a system with no hook.
        changes.insert(0, Change(RENDERER, None, renderer))
    if _inventory(root) != originals:
        raise ValueError('shutdown inventory changed during planning')
    return tuple(changes)
