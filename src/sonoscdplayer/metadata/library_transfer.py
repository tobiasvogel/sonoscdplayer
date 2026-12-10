"""Export and import the CD library as one ZIP file.

The archive holds ``library.json`` (format version 1) and the covers that
belong to its entries: manually uploaded covers (``manual-<token>.jpg``) and
downloaded release covers (``<sha256>.jpg``). Nothing else, and no paths.

Export only reads (SQLite read-only, cover files). Import runs on the player's
metadata executor. It validates the whole archive before writing anything;
then every CD in the file replaces the entry for the same CD on the device,
including manual corrections. CDs that are only on the device stay unchanged.
Covers are written only while they fit the cover budget.
"""
from __future__ import annotations

import copy
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
import zipfile

from sonoscdplayer.metadata.cache import DEFAULT_DB_PATH, DiscCache
from sonoscdplayer.metadata.cover_lock import locked_cover_directory
from sonoscdplayer.metadata.cover_preferences import read_cover_preferences
from sonoscdplayer.metadata.cover_store import DEFAULT_COVER_DIR, CoverStore
from sonoscdplayer.metadata.local_metadata import LocalDiscMetadata, LocalTrackMetadata
from sonoscdplayer.metadata.manual_edits import _valid_stored, disc_token
from sonoscdplayer.metadata.musicbrainz import DiscIdentity

FORMAT = 'sonoscdplayer-library'
VERSION = 1
MAX_ENTRIES = 20000
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_COVER_BYTES = 4 * 1024 * 1024
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_TEXT = 500
DEFAULT_IMPORT_STAGING = Path('/var/lib/sonoscdplayer/library-import')
_DISC_ID = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
_TOC = re.compile(r'^[0-9]{1,7}(?: [0-9]{1,7}){2,101}$')
_RELEASE_ID = re.compile(r'^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$')
_ISRC = re.compile(r'^[A-Z0-9]{12}$')
_MCN = re.compile(r'^[0-9]{13}$')
_METHODS = (None, 'unique', 'confidence', 'consensus', 'majority', 'manual', 'gnudb')
_CDTEXT = ('available', 'absent', 'unavailable', 'failed', 'disabled')


class InvalidArchive(ValueError):
    """The file is not a SonosCDPlayer library export of a supported version."""


def _text(value):
    if value is None:
        return None
    if type(value) is not str or len(value) > MAX_TEXT or any(
            not char.isprintable() for char in value):
        raise InvalidArchive('invalid text')
    return value


def _local(data):
    """Rebuild LocalDiscMetadata with the same types the cache stores."""
    if data is None:
        return None
    if type(data) is not dict or set(data) - {'album', 'artist', 'tracks', 'cdtext_status',
                                              'cdtext_error', 'mcn'}:
        raise InvalidArchive('invalid disc metadata')
    tracks = data.get('tracks')
    if type(tracks) is not list or not 1 <= len(tracks) <= 99:
        raise InvalidArchive('invalid track list')
    rows = []
    for number, track in enumerate(tracks, 1):
        if type(track) is not dict or set(track) - {'number', 'duration_seconds', 'title',
                                                    'artist', 'isrc'}:
            raise InvalidArchive('invalid track')
        duration = track.get('duration_seconds')
        if (track.get('number') != number or type(duration) not in (int, float)
                or not 0 <= duration <= 6000):
            raise InvalidArchive('invalid track')
        isrc = track.get('isrc')
        if isrc is not None and (type(isrc) is not str or not _ISRC.fullmatch(isrc)):
            raise InvalidArchive('invalid ISRC')
        rows.append(LocalTrackMetadata(number, float(duration), _text(track.get('title')),
                                       _text(track.get('artist')), isrc))
    mcn = data.get('mcn')
    if mcn is not None and (type(mcn) is not str or not _MCN.fullmatch(mcn)):
        raise InvalidArchive('invalid catalog number')
    if data.get('cdtext_status') not in _CDTEXT:
        raise InvalidArchive('invalid CD-TEXT status')
    return LocalDiscMetadata(_text(data.get('album')), _text(data.get('artist')), tuple(rows),
                             data['cdtext_status'], _text(data.get('cdtext_error')), mcn)


def _entry(raw):
    """One validated library entry; the same rules as DiscCache.put."""
    keys = {'disc_id', 'toc', 'local', 'release_id', 'match_method', 'confidence_score',
            'confirmed_by_user', 'updated_at', 'manual'}
    if type(raw) is not dict or set(raw) != keys:
        raise InvalidArchive('invalid library entry')
    disc_id, toc = raw['disc_id'], raw['toc']
    if type(disc_id) is not str or not _DISC_ID.fullmatch(disc_id):
        raise InvalidArchive('invalid disc ID')
    if type(toc) is not str or not _TOC.fullmatch(toc):
        raise InvalidArchive('invalid TOC')
    local = _local(raw['local'])
    release_id, method = raw['release_id'], raw['match_method']
    score, confirmed, updated = raw['confidence_score'], raw['confirmed_by_user'], raw['updated_at']
    if method not in _METHODS or type(confirmed) is not bool:
        raise InvalidArchive('invalid release binding')
    if release_id is not None and (type(release_id) is not str or not _RELEASE_ID.fullmatch(release_id)):
        raise InvalidArchive('invalid release ID')
    if release_id is None and (method not in (None, 'gnudb') or score is not None or confirmed):
        raise InvalidArchive('invalid release binding')
    if method == 'gnudb' and release_id is not None:
        raise InvalidArchive('invalid release binding')
    if confirmed and method != 'manual':
        raise InvalidArchive('invalid release binding')
    if score is not None and (type(score) is not int or not 0 <= score <= 100):
        raise InvalidArchive('invalid confidence score')
    if type(updated) is not int or not 0 <= updated <= 4102444800:
        raise InvalidArchive('invalid timestamp')
    if local is None and (release_id is not None or method is not None):
        raise InvalidArchive('release binding without disc metadata')
    manual = raw['manual']
    if type(manual) is not dict or (manual and not _valid_stored(manual)):
        raise InvalidArchive('invalid manual corrections')
    if local is None and not manual:
        raise InvalidArchive('empty library entry')
    return {'identity': DiscIdentity(disc_id, toc), 'local': local, 'release_id': release_id,
            'match_method': method, 'confidence_score': score, 'confirmed_by_user': confirmed,
            'updated_at': updated, 'manual': manual}


def _auto_name(release_id):
    return sha256(release_id.lower().encode('ascii')).hexdigest() + '.jpg'


def _manual_name(identity):
    return 'manual-' + disc_token(identity) + '.jpg'


def _regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_COVER_BYTES


def read_library(cache_path):
    """All entries in one read transaction, as plain JSON-ready dicts."""
    cache = DiscCache(cache_path)
    db = cache._connect()
    if db is None:
        return []
    entries = {}
    try:
        db.execute('BEGIN')
        for row in db.execute('''SELECT disc_id,toc,local_json,release_id,match_method,
                confidence_score,confirmed_by_user,updated_at FROM discs'''):
            if len(entries) >= MAX_ENTRIES:
                raise ValueError('library too large to export')
            entries[(row[0], row[1])] = {
                'disc_id': row[0], 'toc': row[1], 'local': json.loads(row[2]),
                'release_id': row[3], 'match_method': row[4], 'confidence_score': row[5],
                'confirmed_by_user': bool(row[6]), 'updated_at': row[7], 'manual': {}}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_metadata'").fetchone():
            for disc_id, toc, fields in db.execute('SELECT disc_id,toc,fields_json FROM manual_metadata'):
                entry = entries.get((disc_id, toc))
                if entry is None:
                    if len(entries) >= MAX_ENTRIES:
                        raise ValueError('library too large to export')
                    entry = entries[(disc_id, toc)] = {
                        'disc_id': disc_id, 'toc': toc, 'local': None, 'release_id': None,
                        'match_method': None, 'confidence_score': None,
                        'confirmed_by_user': False, 'updated_at': 0, 'manual': {}}
                entry['manual'] = json.loads(fields)
    finally:
        db.close()
    return [entries[key] for key in sorted(entries)]


def export_archive(target, *, cache_path, cover_dir, clock=time.time):
    """Write the ZIP to an open binary file; return (entry count, cover count).

    Entries that would not import again (damaged rows) are left out, so an
    export can always be imported.
    """
    entries = []
    for raw in read_library(cache_path):
        try:
            _entry(raw)
        except InvalidArchive:
            continue
        entries.append(raw)
    cover_dir = Path(cover_dir)
    covers = []
    for raw in entries:
        identity = DiscIdentity(raw['disc_id'], raw['toc'])
        names = [_manual_name(identity)]
        if raw['release_id']:
            names.append(_auto_name(raw['release_id']))
        covers.extend(name for name in names if name not in covers and _regular(cover_dir / name))
    document = {'format': FORMAT, 'version': VERSION,
                'created': int(clock()), 'entries': entries}
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('library.json', json.dumps(document, ensure_ascii=False, indent=1))
        written = 0
        for name in covers:
            try:
                data = (cover_dir / name).read_bytes()
            except OSError:
                continue
            if 0 < len(data) <= MAX_COVER_BYTES:
                archive.writestr(zipfile.ZipInfo('covers/' + name, time.gmtime(clock())[:6]),
                                 data, compress_type=zipfile.ZIP_STORED)
                written += 1
    return len(entries), written


def read_archive(path):
    """Validate the complete archive; return (entries, {cover name: bytes})."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise InvalidArchive('archive too large')
        with zipfile.ZipFile(path) as archive:
            members = {info.filename: info for info in archive.infolist()}
            info = members.pop('library.json', None)
            if info is None or info.file_size > MAX_JSON_BYTES:
                raise InvalidArchive('missing or oversized library.json')
            document = json.loads(archive.read(info).decode('utf-8'))
            if (type(document) is not dict or document.get('format') != FORMAT
                    or document.get('version') != VERSION
                    or type(document.get('entries')) is not list):
                raise InvalidArchive('not a supported library export')
            if len(document['entries']) > MAX_ENTRIES:
                raise InvalidArchive('too many entries')
            entries, seen = [], set()
            for raw in document['entries']:
                entry = _entry(raw)
                key = (entry['identity'].disc_id, entry['identity'].toc)
                if key in seen:
                    raise InvalidArchive('duplicate entry')
                seen.add(key)
                entries.append(entry)
            allowed = {_manual_name(entry['identity']): True for entry in entries}
            allowed.update({_auto_name(entry['release_id']): False
                            for entry in entries if entry['release_id']})
            covers = {}
            for name, member in members.items():
                if name == 'covers/':
                    continue
                short = name[len('covers/'):] if name.startswith('covers/') else None
                if short not in allowed or not 0 < member.file_size <= MAX_COVER_BYTES:
                    raise InvalidArchive('unexpected file in archive')
                data = archive.read(member)
                if not data.startswith(b'\xff\xd8\xff'):
                    raise InvalidArchive('cover is not a JPEG file')
                covers[short] = data
            return entries, covers
    except (OSError, UnicodeError, zipfile.BadZipFile, zipfile.LargeZipFile,
            json.JSONDecodeError, RuntimeError, NotImplementedError) as exc:
        raise InvalidArchive('unreadable archive') from exc


class LibraryImport:
    """Write a validated archive; one SQL transaction, then the covers."""

    def __init__(self, cache_path, cover_dir, ui_path=None):
        self.cache = DiscCache(cache_path)
        self.cover_dir = Path(cover_dir)
        self.ui_path = ui_path

    def apply(self, path, *, current=lambda: True):
        entries, covers = read_archive(path)
        if not current():
            raise ValueError('disc or playback state changed')
        db = self.cache._connect(write=True)
        try:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS manual_metadata (
                disc_id TEXT NOT NULL, toc TEXT NOT NULL,
                fields_json TEXT NOT NULL, PRIMARY KEY (disc_id,toc))''')
            for entry in entries:
                key = (entry['identity'].disc_id, entry['identity'].toc)
                if entry['local'] is None:
                    db.execute('DELETE FROM discs WHERE disc_id=? AND toc=?', key)
                else:
                    db.execute('''INSERT INTO discs
                        (disc_id,toc,local_json,release_id,match_method,confidence_score,
                         confirmed_by_user,updated_at) VALUES (?,?,?,?,?,?,?,?)
                        ON CONFLICT(disc_id,toc) DO UPDATE SET
                        local_json=excluded.local_json, release_id=excluded.release_id,
                        match_method=excluded.match_method,
                        confidence_score=excluded.confidence_score,
                        confirmed_by_user=excluded.confirmed_by_user,
                        updated_at=excluded.updated_at''',
                        (*key, json.dumps(asdict(entry['local']), ensure_ascii=False,
                                          separators=(',', ':')),
                         entry['release_id'], entry['match_method'], entry['confidence_score'],
                         int(entry['confirmed_by_user']), entry['updated_at']))
                if entry['manual']:
                    db.execute('''INSERT INTO manual_metadata (disc_id,toc,fields_json)
                        VALUES (?,?,?) ON CONFLICT(disc_id,toc)
                        DO UPDATE SET fields_json=excluded.fields_json''',
                        (*key, json.dumps(entry['manual'], ensure_ascii=False)))
                else:
                    db.execute('DELETE FROM manual_metadata WHERE disc_id=? AND toc=?', key)
            if not current():
                raise ValueError('disc or playback state changed')
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        written, skipped = self._covers(covers)
        return {'imported_count': len(entries), 'cover_count': written,
                'skipped_covers': skipped}

    def _covers(self, covers):
        """Manual covers first; stop at the cover budget instead of deleting."""
        if not covers:
            return 0, 0
        budget = read_cover_preferences(self.ui_path).budget_mb * 1024 * 1024
        self.cover_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        written = skipped = 0
        order = sorted(covers, key=lambda name: (not name.startswith('manual-'), name))
        with locked_cover_directory(self.cover_dir):
            used = CoverStore(self.cover_dir).used_bytes()
            for name in order:
                data = covers[name]
                target = self.cover_dir / name
                try:
                    old = target.lstat().st_size if _regular(target) else 0
                except OSError:
                    old = 0
                if used - old + len(data) > budget:
                    skipped += 1
                    continue
                fd, temp = tempfile.mkstemp(prefix='.import-cover-', dir=self.cover_dir)
                try:
                    with os.fdopen(fd, 'wb') as output:
                        output.write(data)
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(temp, target)
                finally:
                    if os.path.exists(temp):
                        os.unlink(temp)
                used += len(data) - old
                written += 1
        return written, skipped


def valid_import_id(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{32}', value) is not None


class LibraryTransferWorkflow:
    """One asynchronous import; the result stays in memory for the web client."""

    def _init_library_transfer(self, cache_path, cover_dir, ui_path, staging_dir):
        self._library_import = LibraryImport(cache_path, cover_dir, ui_path)
        self._import_staging = Path(staging_dir)
        self._import_job = None
        self._import_state = {'status': 'idle', 'seq': 0, 'imported_count': 0,
                              'cover_count': 0, 'skipped_covers': 0, 'error': None}

    @property
    def destructive_maintenance_pending(self):
        """Playback stays blocked while an import writes the library."""
        return self._import_job is not None or super().destructive_maintenance_pending

    def enqueue_library_import(self, upload_id):
        if not valid_import_id(upload_id):
            raise ValueError('invalid import identifier')
        if self._import_job is not None:
            raise RuntimeError('import already pending')
        if (self._maintenance_job is not None or self._library_manage_job is not None or
                self._edit_jobs or self._cover_pending is not None or
                self._release_selection is not None or
                getattr(self, '_reset_job', None) is not None):
            raise RuntimeError('metadata write pending')
        if self._last_toc is not None:
            raise ValueError('eject the CD before importing')
        path = self._import_staging / (upload_id + '.zip')

        def current():
            return self._last_toc is None

        def work():
            try:
                return self._library_import.apply(path, current=current)
            finally:
                path.unlink(missing_ok=True)
        self._import_state.update(status='working', imported_count=0, cover_count=0,
                                  skipped_covers=0, error=None)
        self._import_state['seq'] += 1
        self._import_job = self._executor.submit(work)
        return self._import_state['seq']

    def _poll_library_transfer(self):
        if self._import_job is None or not self._import_job.done():
            return False
        future = self._import_job
        self._import_job = None
        try:
            result = future.result()
        except InvalidArchive:
            self._import_state.update(status='error', error='metadata.error.library_import_invalid')
        except Exception:
            self._import_state.update(status='error', error='metadata.error.library_import_failed')
        else:
            self._import_state.update(status='ready', error=None, **result)
        self._import_state['seq'] += 1
        return True

    def library_snapshot(self):
        snapshot = super().library_snapshot()
        snapshot['library']['transfer'] = copy.deepcopy(self._import_state)
        return snapshot


def export_installed(target):
    """Export the installed library (web service, read-only)."""
    return export_archive(target, cache_path=DEFAULT_DB_PATH, cover_dir=DEFAULT_COVER_DIR)


def main(argv=None):
    """Export from the command line, for example on a device without the web client."""
    import argparse
    parser = argparse.ArgumentParser(description='Export the CD library as a ZIP file (read-only).')
    parser.add_argument('--output', type=Path, required=True, help='ZIP file to create')
    parser.add_argument('--db', type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument('--covers', type=Path, default=DEFAULT_COVER_DIR)
    args = parser.parse_args(argv)
    try:
        with open(args.output, 'xb') as target:
            entries, covers = export_archive(target, cache_path=args.db, cover_dir=args.covers)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Library export: {exc}\n')
    print(f'Exported {entries} CDs and {covers} covers to {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
