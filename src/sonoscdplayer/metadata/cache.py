"""Remember disc metadata in SQLite, so a known CD needs no MusicBrainz lookup.

Keyed by MusicBrainz disc ID and full TOC. ``reset-disc`` (menu "Reset CD
entry") deletes an entry. No audio or drive access.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import sqlite3
import time

from sonoscdplayer.metadata.local_metadata import LocalDiscMetadata, LocalTrackMetadata
from sonoscdplayer.metadata.musicbrainz import DiscIdentity

DEFAULT_DB_PATH = Path('/var/lib/sonoscdplayer/metadata.sqlite3')


def has_manual_metadata_table(database) -> bool:
    """Whether the table of manual corrections exists.

    It came after the first version of the cache and is created with the first
    correction, so a cache without it is normal.
    """
    return database.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='manual_metadata'").fetchone() is not None


def create_manual_metadata_table(database) -> None:
    """Create the table of manual corrections if it does not exist yet."""
    database.execute('''CREATE TABLE IF NOT EXISTS manual_metadata (
        disc_id TEXT NOT NULL, toc TEXT NOT NULL,
        fields_json TEXT NOT NULL, PRIMARY KEY (disc_id,toc))''')


@dataclass(frozen=True)
class CachedDisc:
    """A cache entry: local metadata plus the chosen MusicBrainz release."""
    local: LocalDiscMetadata
    release_id: str | None
    match_method: str | None
    confidence_score: int | None
    confirmed_by_user: bool
    updated_at: int


class DiscCache:
    """Cache is keyed by BOTH DiscID and full TOC to avoid accidental collisions."""

    def __init__(self, path=DEFAULT_DB_PATH):
        self.path = Path(path)

    def connect(self, *, write=False):
        """An SQLite connection to the cache; the caller closes it.

        Read-only by default, then None while there is no cache file yet.
        With write=True the file and the discs table are created when missing.
        """
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            previous_mask = os.umask(0o077)
            try:
                database = sqlite3.connect(self.path, timeout=3, isolation_level=None)
            finally:
                os.umask(previous_mask)
            database.execute('PRAGMA journal_mode=DELETE')
            database.execute('''CREATE TABLE IF NOT EXISTS discs (
                disc_id TEXT NOT NULL, toc TEXT NOT NULL,
                local_json TEXT NOT NULL, release_id TEXT, match_method TEXT,
                confidence_score INTEGER, confirmed_by_user INTEGER NOT NULL,
                updated_at INTEGER NOT NULL, PRIMARY KEY(disc_id,toc))''')
            database.execute('PRAGMA user_version=1')
            return database
        if not self.path.is_file():
            return None
        database = sqlite3.connect(f'file:{self.path}?mode=ro', uri=True, timeout=3)
        if database.execute('PRAGMA user_version').fetchone()[0] != 1:
            database.close()
            raise ValueError('unsupported metadata cache schema')
        return database

    def get(self, identity: DiscIdentity) -> CachedDisc | None:
        """The entry for this disc, or None."""
        database = self.connect()
        if database is None:
            return None
        try:
            row = database.execute('''SELECT local_json,release_id,match_method,
                confidence_score,confirmed_by_user,updated_at FROM discs
                WHERE disc_id=? AND toc=?''',
                (identity.disc_id, identity.toc)).fetchone()
        finally:
            database.close()
        if row is None:
            return None
        try:
            stored_metadata = json.loads(row[0])
            local = LocalDiscMetadata(
                stored_metadata['album'], stored_metadata['artist'],
                tuple(LocalTrackMetadata(**track) for track in stored_metadata['tracks']),
                stored_metadata['cdtext_status'], stored_metadata.get('cdtext_error'),
                stored_metadata.get('mcn'))
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError('invalid cached disc metadata') from exc
        return CachedDisc(local, row[1], row[2], row[3], bool(row[4]), row[5])

    def delete(self, identity: DiscIdentity) -> bool:
        """Remove this disc's entry, also a manually confirmed one."""
        if not self.path.is_file():
            return False
        database = self.connect(write=True)
        try:
            with database:
                cursor = database.execute('DELETE FROM discs WHERE disc_id=? AND toc=?',
                                          (identity.disc_id, identity.toc))
            return cursor.rowcount > 0
        finally:
            database.close()

    def put(self, identity: DiscIdentity, local: LocalDiscMetadata, *,
            release_id=None, match_method=None, confidence_score=None,
            confirmed_by_user=False) -> bool:
        """Never replace a manually confirmed release with another release."""
        if match_method not in (None, 'unique', 'confidence', 'consensus', 'majority', 'manual', 'gnudb'):
            raise ValueError('invalid match method')
        if release_id is None and (match_method not in (None, 'gnudb') or confidence_score is not None
                                   or confirmed_by_user):
            raise ValueError('binding fields without release ID')
        if match_method == 'gnudb' and release_id is not None:
            raise ValueError('GnuDB has no MusicBrainz release ID')
        if confirmed_by_user and match_method != 'manual':
            raise ValueError('manual confirmation must use manual method')
        if confidence_score is not None and (type(confidence_score) is not int
                                             or not 0 <= confidence_score <= 100):
            raise ValueError('invalid confidence score')
        if release_id is not None and (type(release_id) is not str or not release_id):
            raise ValueError('invalid release ID')
        local_json = json.dumps(asdict(local), ensure_ascii=False, separators=(',', ':'))
        database = self.connect(write=True)
        try:
            database.execute('BEGIN IMMEDIATE')
            old = database.execute('''SELECT release_id,match_method,confidence_score,
                confirmed_by_user FROM discs WHERE disc_id=? AND toc=?''',
                (identity.disc_id, identity.toc)).fetchone()
            # A lower-trust CDDB match must never replace an established
            # MusicBrainz binding, including an automatically selected one.
            if match_method == 'gnudb' and old and (old[0] is not None or old[3]):
                database.rollback()
                return False
            if old and old[3] and release_id != old[0]:
                database.rollback()
                return False
            if old and old[3]:
                match_method, confirmed_by_user = 'manual', True
                confidence_score = old[2]
            database.execute('''INSERT INTO discs
                (disc_id,toc,local_json,release_id,match_method,confidence_score,
                 confirmed_by_user,updated_at) VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(disc_id,toc) DO UPDATE SET
                local_json=excluded.local_json,
                release_id=excluded.release_id,
                match_method=excluded.match_method,
                confidence_score=excluded.confidence_score,
                confirmed_by_user=excluded.confirmed_by_user,
                updated_at=excluded.updated_at''',
                (identity.disc_id, identity.toc, local_json, release_id, match_method,
                 confidence_score, int(confirmed_by_user), int(time.time())))
            database.commit()
            return True
        except Exception:
            database.rollback()
            raise
        finally:
            database.close()
