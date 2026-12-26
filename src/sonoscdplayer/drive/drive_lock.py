"""One lock per drive, so that our processes never use the drive at once.

The CD reader, the disc monitor and the motor commands (spin-down, wake-up,
eject) all take this lock first. It is an advisory file lock in the user's
private runtime directory; other programs are not stopped by it.
"""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import tempfile


def lock_path(device):
    """Lock file for ``/dev/srN`` in the private runtime directory.

    Raises:
        ValueError: not a /dev/srN device.
        PermissionError: the directory is not private to this user.
    """
    if not re.fullmatch(r'/dev/sr[0-9]+', device):
        raise ValueError('invalid optical drive device')
    root, _repaired = prepare_drive_lock_directory()
    return root / ('sonoscdplayer-drive-' + device.rsplit('/', 1)[1] + '.lock')


def prepare_drive_lock_directory():
    """Validate the drive lock directory before startup CD I/O.

    Repair only the known 0600 umask error in our own private fallback.
    Never change permissions of XDG_RUNTIME_DIR or foreign directories.
    Return (directory, repaired) for a startup log message.
    """
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR')
    root = Path(runtime_dir or (Path(tempfile.gettempdir()) / f'sonoscdplayer-{os.getuid()}'))
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        pass
    # O_NOFOLLOW and fstat/fchmod prevent replacing a checked symlink.
    directory_descriptor = os.open(root,
                                   os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    repaired = False
    try:
        file_status = os.fstat(directory_descriptor)
        if file_status.st_uid != os.getuid() or file_status.st_mode & 0o077:
            raise PermissionError('drive lock directory must be private and owned by current user')
        if not runtime_dir and (file_status.st_mode & 0o777) == 0o600:
            os.fchmod(directory_descriptor, 0o700)
            repaired = True
            file_status = os.fstat(directory_descriptor)
        if (file_status.st_mode & 0o700) != 0o700:
            raise PermissionError('drive lock directory needs owner rwx permissions')
    finally:
        os.close(directory_descriptor)
    return root, repaired


@contextmanager
def drive_lock(device, *, blocking=True):
    """Hold the drive's lock for the ``with`` block; yields True if acquired.

    With ``blocking=False`` it yields False at once if the lock is taken.
    """
    path = lock_path(device)
    lock_file_descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                                   0o600)
    try:
        file_status = os.fstat(lock_file_descriptor)
        if file_status.st_uid != os.getuid() or file_status.st_mode & 0o077:
            raise PermissionError('drive lock file is not private')
        try:
            fcntl.flock(lock_file_descriptor, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(lock_file_descriptor, fcntl.LOCK_UN)
    finally:
        os.close(lock_file_descriptor)
