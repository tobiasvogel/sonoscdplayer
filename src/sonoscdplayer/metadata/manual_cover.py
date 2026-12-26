"""WEB-03c: disc-qualified manual covers; only the metadata executor writes files.

The HTTP service stages opaque, short-lived bytes. The player authorizes an
upload for the currently inserted TOC; Pillow decodes and bounds it off-thread.
Manual covers are distinct from release-shared Cover Art Archive images.
"""
from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import Lock

from sonoscdplayer.metadata.cover_store import CoverBudgetFull, CoverStore, DEFAULT_COVER_DIR
from sonoscdplayer.metadata.cover_lock import locked_cover_directory
from sonoscdplayer.metadata.cover_preferences import read_cover_preferences
from sonoscdplayer.metadata.manual_edits import disc_token_from_identity

MAX_UPLOAD_BYTES = 4 * 1024 * 1024
MAX_PIXELS = 20_000_000
DEFAULT_STAGING = Path('/var/lib/sonoscdplayer/cover-staging')
_UPLOAD_ID = re.compile(r'^[0-9a-f]{32}$')


def valid_upload_id(value):
    """True for a 32-digit lowercase hexadecimal upload identifier."""
    return type(value) is str and _UPLOAD_ID.fullmatch(value) is not None


class ManualCoverStore:
    """One private JPEG per complete CD identity, not per MusicBrainz release."""

    def __init__(self, cover_dir=DEFAULT_COVER_DIR, staging_dir=DEFAULT_STAGING,
                 ui_path=None):
        self.cover_dir = Path(cover_dir)
        self.staging_dir = Path(staging_dir)
        self.preferences = read_cover_preferences(ui_path)

    def path(self, identity):
        """Where the uploaded cover of this disc is stored."""
        return self.cover_dir / ('manual-' + disc_token_from_identity(identity) + '.jpg')

    def find(self, identity):
        """The disc's uploaded cover file, or None if there is none."""
        path = self.path(identity)
        try:
            return path if path.is_file() and path.stat().st_size > 0 else None
        except OSError:
            return None

    def _jpeg(self, payload):
        try:
            from PIL import Image, ImageOps, UnidentifiedImageError
        except ImportError as exc:
            raise ValueError('image decoder unavailable') from exc
        if not 0 < len(payload) <= MAX_UPLOAD_BYTES:
            raise ValueError('invalid cover size')
        try:
            with Image.open(BytesIO(payload)) as img:
                if img.format not in ('JPEG', 'PNG') or img.width * img.height > MAX_PIXELS:
                    raise ValueError('invalid cover image')
                img.load()
                oriented = ImageOps.exif_transpose(img)
                oriented.thumbnail((self.preferences.max_dimension_px,
                                    self.preferences.max_dimension_px), Image.Resampling.LANCZOS)
                rgb = oriented.convert('RGB')
                result = BytesIO()
                rgb.save(result, format='JPEG', quality=self.preferences.jpeg_quality,
                         optimize=True)
                return result.getvalue()
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise ValueError('invalid cover image') from exc

    def save(self, identity, upload_id, *, is_still_current, guarded_replace=None):
        """Consume the staged file exactly once, even on error or stale CD."""
        if not valid_upload_id(upload_id):
            raise ValueError('invalid upload identifier')
        staged = self.staging_dir / (upload_id + '.upload')
        try:
            file_descriptor = os.open(staged, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
            with os.fdopen(file_descriptor, 'rb') as source:
                file_status = os.fstat(source.fileno())
                if (not stat.S_ISREG(file_status.st_mode)
                        or not 0 < file_status.st_size <= MAX_UPLOAD_BYTES):
                    raise ValueError('invalid staged cover')
                upload_bytes = source.read(MAX_UPLOAD_BYTES + 1)
            encoded = self._jpeg(upload_bytes)
            if not is_still_current():
                raise ValueError('disc changed')
            self.cover_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            # CoverStore downloads and prune-auto use this same advisory lock.
            with locked_cover_directory(self.cover_dir):
                if not is_still_current():
                    raise ValueError('disc changed')
                path = self.path(identity)
                existing_size = path.stat().st_size if path.is_file() else 0
                budget = self.preferences.budget_mb * 1024 * 1024
                if (CoverStore(self.cover_dir).used_bytes() - existing_size + len(encoded) > budget):
                    raise CoverBudgetFull('cover storage budget reached')
                file_descriptor, temporary_path = tempfile.mkstemp(prefix='.manual-cover-',
                                                                   dir=self.cover_dir)
                try:
                    with os.fdopen(file_descriptor, 'wb') as output:
                        output.write(encoded)
                        output.flush()
                        os.fsync(output.fileno())
                    if guarded_replace is not None:
                        guarded_replace(lambda: os.replace(temporary_path, path))
                    else:
                        if not is_still_current():
                            raise ValueError('disc changed')
                        os.replace(temporary_path, path)
                finally:
                    if os.path.exists(temporary_path):
                        os.unlink(temporary_path)
            return str(path)
        finally:
            staged.unlink(missing_ok=True)

    def remove(self, identity, *, is_still_current, guarded_remove=None):
        """Delete the disc's uploaded cover, only while ``is_still_current()``
        (or inside ``guarded_remove``).

        Raises:
            ValueError: the disc changed.
        """
        def action():
            with locked_cover_directory(self.cover_dir):
                self.path(identity).unlink(missing_ok=True)
        if guarded_remove is not None:
            guarded_remove(action)
        else:
            if not is_still_current():
                raise ValueError('disc changed')
            action()
        return None


class ManualCoverWorkflow:
    """Methods invoked by the single serialized player; file I/O is async."""

    def _init_manual_covers(self, cover_dir, ui_path, staging_dir=DEFAULT_STAGING):
        self._manual_covers = ManualCoverStore(cover_dir, staging_dir, ui_path)
        self._cover_pending = None
        self._cover_path = None
        self._cover_seq = 0
        self._cover_error = None
        self._manual_cover_generation = 0
        self._cover_gate = Lock()

    def _reset_manual_covers(self):
        with self._cover_gate:
            self._manual_cover_generation += 1
        self._cover_path = None
        self._cover_error = None
        self._cover_seq += 1

    def _cover_identity(self, disc_token):
        if type(disc_token) is not str or not _UPLOAD_ID.fullmatch(disc_token):
            raise ValueError('invalid disc token')
        if self._last_toc is None or self._result is None:
            raise ValueError('no identified disc ready')
        identity = self._identify(self._last_toc)
        if (disc_token_from_identity(identity) != disc_token
                or self._result.get('edit_token') != disc_token):
            raise ValueError('disc changed; reload metadata')
        return identity

    def enqueue_cover(self, *, disc_token, upload_id=None, remove=False):
        """Store an uploaded cover or remove the manual cover in the background.

        Raises:
            ValueError: invalid token or upload, or both or neither requested.
            RuntimeError: a cover operation is still pending.
        """
        identity = self._cover_identity(disc_token)
        if type(remove) is not bool or (remove == (upload_id is not None)):
            raise ValueError('select upload or removal')
        if upload_id is not None and not valid_upload_id(upload_id):
            raise ValueError('invalid upload identifier')
        if self._cover_pending is not None:
            raise RuntimeError('cover operation already pending')
        manual_cover_generation = self._manual_cover_generation
        def is_still_current():
            return self._manual_cover_generation == manual_cover_generation
        def work():
            commit_if_same_disc = lambda action: self._cover_commit(manual_cover_generation, action)
            if remove:
                return self._manual_covers.remove(identity, is_still_current=is_still_current,
                                                  guarded_remove=commit_if_same_disc)
            return self._manual_covers.save(identity, upload_id, is_still_current=is_still_current,
                                            guarded_replace=commit_if_same_disc)
        self._cover_pending = (disc_token, self._executor.submit(work), manual_cover_generation)

    def _cover_commit(self, manual_cover_generation, action):
        with self._cover_gate:
            if self._manual_cover_generation != manual_cover_generation:
                raise ValueError('disc changed')
            return action()

    def _poll_manual_covers(self):
        if self._cover_pending is None or not self._cover_pending[1].done():
            return False
        disc_token, future, manual_cover_generation = self._cover_pending
        self._cover_pending = None
        # A disc token is identical after eject and reinsertion of the same CD.
        # Reject results and errors from an earlier cover session as well.
        if (manual_cover_generation != self._manual_cover_generation or self._result is None or
                self._result.get('edit_token') != disc_token):
            return False
        try:
            self._cover_path = future.result()
            self._cover_error = None
        except CoverBudgetFull:
            self._cover_error = 'metadata.error.cover_budget_full'
        except Exception:
            self._cover_error = 'metadata.error.cover_save_failed'
        self._cover_seq += 1
        return True

    def _manual_cover_snapshot(self, snapshot):
        if snapshot is None:
            return None
        if self._cover_path is not None:
            snapshot['cover_file'] = self._cover_path
            snapshot['cover_status'] = 'manual'
        snapshot['cover_manual'] = self._cover_path is not None
        snapshot['cover_seq'] = self._cover_seq
        snapshot['cover_error'] = self._cover_error
        return snapshot
