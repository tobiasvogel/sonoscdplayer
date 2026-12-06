"""Bind a reviewed native build to the simulated shutdown migration.

No production entry point. A digest must come from an independently reviewed
administrator-controlled build, not from an untrusted binary or its output.
The dry-run is not a sandbox: only trusted code may be executed. The sealed
Linux memfd binds execution to the exact immutable bytes passed to the planner.
"""
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from tools.native_display_metadata import matches_swap_metadata
from tools.plan_shutdown_migration import _read, plan_migration
from tools.install_shutdown_migration import install_simulated


def _read_reviewed(path, digest):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError('build path must be absolute and canonical')
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('invalid reviewed renderer digest')
    for parent in path.parents:
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022):
            raise ValueError('unsafe build directory')
    artifact = _read(path)
    if (artifact.uid != 0 or not artifact.mode & 0o100
            or not artifact.data.startswith(b'\x7fELF')
            or artifact.digest != digest):
        raise ValueError('renderer does not match reviewed build')
    return artifact.data


def _sealed_dry_run(data):
    fd = os.memfd_create('shutdown-renderer', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as out:
            out.write(data)
            out.flush()
        os.fchmod(fd, 0o500)
        seals = (fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK
                 | fcntl.F_SEAL_SEAL)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, seals)
        if fcntl.fcntl(fd, fcntl.F_GET_SEALS) & seals != seals:
            raise ValueError('renderer sealing failed')
        # The reviewed native renderer is expected to emit one short line.
        # A file avoids unbounded RAM use if a faulty build emits more output.
        with tempfile.TemporaryFile() as output:
            subprocess.run(
                [f'/proc/self/fd/{fd}', 'swap_wait', '--dry-run'],
                pass_fds=(fd,), cwd='/', env={'LANG': 'C', 'LC_ALL': 'C'},
                stdin=subprocess.DEVNULL, stdout=output,
                stderr=subprocess.DEVNULL, timeout=5, check=True)
            output.seek(0)
            record = output.read(1025)
            if len(record) > 1024:
                raise ValueError('oversized renderer metadata')
            return record.decode('ascii')
    finally:
        os.close(fd)


def verify_renderer(path, *, reviewed_sha256, config, spec):
    """Return the exact reviewed bytes and metadata from their sealed execution."""
    data = _read_reviewed(path, reviewed_sha256)
    output = _sealed_dry_run(data)
    if not matches_swap_metadata(output, config, spec):
        raise ValueError('reviewed renderer metadata differs')
    return data, output


def install_verified_simulated(root, backup, *, renderer_path, reviewed_sha256,
                               config, spec, guarded_hook, reviewed_originals,
                               authorize=False):
    """Reverify the build, replan and compare against the durable backup.

    This explicit preflight executes a trusted native dry-run even in preview.
    The existing offline planner and installer remain available for synthetic
    tests only. No live build, service activation or system installation occurs.
    """
    if type(authorize) is not bool:
        raise ValueError('authorization must be boolean')
    root = Path(root)
    if root.resolve() == Path('/') or root.absolute() != root.resolve():
        raise ValueError('not a simulated root')
    data, output = verify_renderer(renderer_path, reviewed_sha256=reviewed_sha256,
                                   config=config, spec=spec)
    changes = plan_migration(root, renderer=data, dry_run=output, config=config,
                             spec=spec, guarded_hook=guarded_hook,
                             reviewed_originals=reviewed_originals)
    return install_simulated(root, backup, changes, authorize=authorize)
