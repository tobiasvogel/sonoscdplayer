"""Hand an uploaded library archive to the player, like cover uploads.

The web service only stores the raw bytes under an unguessable name. The
player validates and imports the archive and deletes the file afterwards.
"""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import stat
import time

from sonoscdplayer.metadata.library_transfer import MAX_ARCHIVE_BYTES, valid_import_id

MAX_STAGED_FILES = 2
MAX_STAGE_AGE_SECONDS = 3600


def staging_dir(state_dir) -> Path:
    """Where uploaded library ZIP files wait for the import."""
    return Path(state_dir) / 'library-import'


def stage_archive(stream, length, state_dir):
    """Copy exactly ``length`` bytes into a private file; return its id."""
    if type(length) is not int or not 0 < length <= MAX_ARCHIVE_BYTES:
        raise ValueError('invalid archive size')
    directory = staging_dir(state_dir)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    now = time.time()
    existing = 0
    for entry in directory.iterdir():
        if not (entry.name.endswith('.zip') and valid_import_id(entry.name[:-4])):
            continue
        file_status = entry.lstat()
        if (not stat.S_ISREG(file_status.st_mode)
                or now - file_status.st_mtime > MAX_STAGE_AGE_SECONDS):
            entry.unlink(missing_ok=True)
        else:
            existing += 1
    if existing >= MAX_STAGED_FILES:
        raise ValueError('an import is already pending')
    upload_id = secrets.token_hex(16)
    path = directory / (upload_id + '.zip')
    file_descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(file_descriptor, 'wb') as staged_file:
            remaining = length
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError('incomplete upload')
                staged_file.write(chunk)
                remaining -= len(chunk)
        return upload_id
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def discard_archive(state_dir, upload_id):
    """Delete a staged library ZIP; an invalid identifier is ignored."""
    if valid_import_id(upload_id):
        (staging_dir(state_dir) / (upload_id + '.zip')).unlink(missing_ok=True)
