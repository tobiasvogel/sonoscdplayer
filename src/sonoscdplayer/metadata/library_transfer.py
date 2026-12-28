"""Export and import the CD library as one ZIP file.

The archive holds ``library.json`` (format version 1) and the covers that
belong to its entries: manually uploaded covers (``manual-<token>.jpg``) and
downloaded release covers (``<sha256>.jpg``). Nothing else, and no paths.

Export only reads (SQLite read-only, cover files). Import runs on the player's
metadata executor, also while a CD is inserted or playing; an inserted CD
shows imported data after it is inserted again. It validates the whole archive before writing anything;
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

from sonoscdplayer.metadata.cache import (DEFAULT_DB_PATH, DiscCache,
                                          create_manual_metadata_table, has_manual_metadata_table)
from sonoscdplayer.metadata.cover_lock import locked_cover_directory
from sonoscdplayer.metadata.cover_preferences import read_cover_preferences
from sonoscdplayer.metadata.cover_store import DEFAULT_COVER_DIR, CoverStore
from sonoscdplayer.metadata.local_metadata import LocalDiscMetadata, LocalTrackMetadata
from sonoscdplayer.metadata.manual_edits import _are_valid_manual_fields, disc_token_from_identity
from sonoscdplayer.metadata.musicbrainz import DiscIdentity
from sonoscdplayer.metadata.pending_writes import (WRITES_BEFORE_LIBRARY_IMPORT,
                                                   refuse_if_metadata_write_pending)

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


def _local(local_fields):
    """Rebuild LocalDiscMetadata with the same types the cache stores."""
    if local_fields is None:
        return None
    if type(local_fields) is not dict or set(local_fields) - {
            'album', 'artist', 'tracks', 'cdtext_status', 'cdtext_error', 'mcn'}:
        raise InvalidArchive('invalid disc metadata')
    tracks = local_fields.get('tracks')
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
    mcn = local_fields.get('mcn')
    if mcn is not None and (type(mcn) is not str or not _MCN.fullmatch(mcn)):
        raise InvalidArchive('invalid catalog number')
    if local_fields.get('cdtext_status') not in _CDTEXT:
        raise InvalidArchive('invalid CD-TEXT status')
    return LocalDiscMetadata(_text(local_fields.get('album')), _text(local_fields.get('artist')),
                             tuple(rows), local_fields['cdtext_status'],
                             _text(local_fields.get('cdtext_error')), mcn)


def _entry(archive_entry):
    """One validated library entry; the same rules as DiscCache.put."""
    keys = {'disc_id', 'toc', 'local', 'release_id', 'match_method', 'confidence_score',
            'confirmed_by_user', 'updated_at', 'manual'}
    if type(archive_entry) is not dict or set(archive_entry) != keys:
        raise InvalidArchive('invalid library entry')
    disc_id, toc = archive_entry['disc_id'], archive_entry['toc']
    if type(disc_id) is not str or not _DISC_ID.fullmatch(disc_id):
        raise InvalidArchive('invalid disc ID')
    if type(toc) is not str or not _TOC.fullmatch(toc):
        raise InvalidArchive('invalid TOC')
    local = _local(archive_entry['local'])
    release_id, method = archive_entry['release_id'], archive_entry['match_method']
    score = archive_entry['confidence_score']
    confirmed = archive_entry['confirmed_by_user']
    updated = archive_entry['updated_at']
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
    manual = archive_entry['manual']
    if type(manual) is not dict or (manual and not _are_valid_manual_fields(manual)):
        raise InvalidArchive('invalid manual corrections')
    if local is None and not manual:
        raise InvalidArchive('empty library entry')
    return {'identity': DiscIdentity(disc_id, toc), 'local': local, 'release_id': release_id,
            'match_method': method, 'confidence_score': score, 'confirmed_by_user': confirmed,
            'updated_at': updated, 'manual': manual}


def _auto_name(release_id):
    return sha256(release_id.lower().encode('ascii')).hexdigest() + '.jpg'


def _manual_name(identity):
    return 'manual-' + disc_token_from_identity(identity) + '.jpg'


def _regular(path):
    try:
        file_status = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(file_status.st_mode) and 0 < file_status.st_size <= MAX_COVER_BYTES


def read_library(cache_path):
    """All entries in one read transaction, as plain JSON-ready dicts."""
    cache = DiscCache(cache_path)
    database = cache.connect()
    if database is None:
        return []
    entries = {}
    try:
        database.execute('BEGIN')
        for row in database.execute('''SELECT disc_id,toc,local_json,release_id,match_method,
                confidence_score,confirmed_by_user,updated_at FROM discs'''):
            if len(entries) >= MAX_ENTRIES:
                raise ValueError('library too large to export')
            entries[(row[0], row[1])] = {
                'disc_id': row[0], 'toc': row[1], 'local': json.loads(row[2]),
                'release_id': row[3], 'match_method': row[4], 'confidence_score': row[5],
                'confirmed_by_user': bool(row[6]), 'updated_at': row[7], 'manual': {}}
        if has_manual_metadata_table(database):
            for disc_id, toc, fields in database.execute(
                    'SELECT disc_id,toc,fields_json FROM manual_metadata'):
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
        database.close()
    return [entries[disc_id_and_toc] for disc_id_and_toc in sorted(entries)]


def export_archive(output_file, *, cache_path, cover_dir, clock=time.time):
    """Write the ZIP to an open binary file; return (entry count, cover count).

    Entries that would not import again (damaged rows) are left out, so an
    export can always be imported.
    """
    entries = []
    for library_entry in read_library(cache_path):
        try:
            _entry(library_entry)
        except InvalidArchive:
            continue
        entries.append(library_entry)
    cover_dir = Path(cover_dir)
    covers = []
    for library_entry in entries:
        identity = DiscIdentity(library_entry['disc_id'], library_entry['toc'])
        names = [_manual_name(identity)]
        if library_entry['release_id']:
            names.append(_auto_name(library_entry['release_id']))
        covers.extend(name for name in names if name not in covers and _regular(cover_dir / name))
    document = {'format': FORMAT, 'version': VERSION,
                'created': int(clock()), 'entries': entries}
    with zipfile.ZipFile(output_file, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        document_bytes = json.dumps(document, ensure_ascii=False, indent=1).encode('utf-8')
        if len(document_bytes) > MAX_JSON_BYTES:
            raise ValueError('library.json too large to import')
        archive.writestr('library.json', document_bytes)
        written = 0
        for name in covers:
            try:
                cover_bytes = (cover_dir / name).read_bytes()
            except OSError:
                continue
            # Skip damaged covers that would invalidate the entire import.
            if len(cover_bytes) <= MAX_COVER_BYTES and cover_bytes.startswith(b'\xff\xd8\xff'):
                archive.writestr(zipfile.ZipInfo('covers/' + name, time.gmtime(clock())[:6]),
                                 cover_bytes, compress_type=zipfile.ZIP_STORED)
                written += 1
    # Include ZIP headers and the central directory in the import limit.
    if output_file.tell() > MAX_ARCHIVE_BYTES:
        raise ValueError('library archive too large to import')
    return len(entries), written


def read_archive(path):
    """Validate the complete archive; return (entries, {cover name: bytes})."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise InvalidArchive('archive too large')
        with zipfile.ZipFile(path) as archive:
            members = {member_info.filename: member_info for member_info in archive.infolist()}
            library_json_info = members.pop('library.json', None)
            if library_json_info is None or library_json_info.file_size > MAX_JSON_BYTES:
                raise InvalidArchive('missing or oversized library.json')
            document = json.loads(archive.read(library_json_info).decode('utf-8'))
            if (type(document) is not dict or document.get('format') != FORMAT
                    or document.get('version') != VERSION
                    or type(document.get('entries')) is not list):
                raise InvalidArchive('not a supported library export')
            if len(document['entries']) > MAX_ENTRIES:
                raise InvalidArchive('too many entries')
            entries, seen = [], set()
            for archive_entry in document['entries']:
                entry = _entry(archive_entry)
                disc_id_and_toc = (entry['identity'].disc_id, entry['identity'].toc)
                if disc_id_and_toc in seen:
                    raise InvalidArchive('duplicate entry')
                seen.add(disc_id_and_toc)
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
                cover_bytes = archive.read(member)
                if not cover_bytes.startswith(b'\xff\xd8\xff'):
                    raise InvalidArchive('cover is not a JPEG file')
                covers[short] = cover_bytes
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

    def apply(self, path, *, is_still_current=lambda: True):
        """Import a library ZIP in one transaction: discs from the file replace the
        same discs, other discs stay; covers are written after the commit.

        Returns:
            Counts of imported discs and covers.

        Raises:
            ValueError: invalid archive, or the disc or playback changed meanwhile.
        """
        entries, covers = read_archive(path)
        if not is_still_current():
            raise ValueError('disc or playback state changed')
        database = self.cache.connect(write=True)
        try:
            database.execute('BEGIN IMMEDIATE')
            create_manual_metadata_table(database)
            for entry in entries:
                disc_id_and_toc = (entry['identity'].disc_id, entry['identity'].toc)
                if entry['local'] is None:
                    database.execute('DELETE FROM discs WHERE disc_id=? AND toc=?', disc_id_and_toc)
                else:
                    database.execute('''INSERT INTO discs
                        (disc_id,toc,local_json,release_id,match_method,confidence_score,
                         confirmed_by_user,updated_at) VALUES (?,?,?,?,?,?,?,?)
                        ON CONFLICT(disc_id,toc) DO UPDATE SET
                        local_json=excluded.local_json, release_id=excluded.release_id,
                        match_method=excluded.match_method,
                        confidence_score=excluded.confidence_score,
                        confirmed_by_user=excluded.confirmed_by_user,
                        updated_at=excluded.updated_at''',
                        (*disc_id_and_toc, json.dumps(asdict(entry['local']), ensure_ascii=False,
                                                      separators=(',', ':')),
                         entry['release_id'], entry['match_method'], entry['confidence_score'],
                         int(entry['confirmed_by_user']), entry['updated_at']))
                if entry['manual']:
                    database.execute('''INSERT INTO manual_metadata (disc_id,toc,fields_json)
                        VALUES (?,?,?) ON CONFLICT(disc_id,toc)
                        DO UPDATE SET fields_json=excluded.fields_json''',
                        (*disc_id_and_toc, json.dumps(entry['manual'], ensure_ascii=False)))
                else:
                    database.execute('DELETE FROM manual_metadata WHERE disc_id=? AND toc=?',
                                     disc_id_and_toc)
            if not is_still_current():
                raise ValueError('disc or playback state changed')
            database.commit()
        except Exception:
            database.rollback()
            raise
        finally:
            database.close()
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
                cover_bytes = covers[name]
                destination_path = self.cover_dir / name
                try:
                    old_cover_size = (destination_path.lstat().st_size
                                      if _regular(destination_path) else 0)
                except OSError:
                    old_cover_size = 0
                if used - old_cover_size + len(cover_bytes) > budget:
                    skipped += 1
                    continue
                file_descriptor, temporary_path = tempfile.mkstemp(prefix='.import-cover-',
                                                                   dir=self.cover_dir)
                try:
                    with os.fdopen(file_descriptor, 'wb') as output:
                        output.write(cover_bytes)
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(temporary_path, destination_path)
                finally:
                    if os.path.exists(temporary_path):
                        os.unlink(temporary_path)
                used += len(cover_bytes) - old_cover_size
                written += 1
        return written, skipped


def valid_import_id(value):
    """True for a 32-digit lowercase hexadecimal import identifier."""
    return type(value) is str and re.fullmatch(r'[0-9a-f]{32}', value) is not None


class LibraryTransferWorkflow:
    """One asynchronous import; the result stays in memory for the web client."""

    def _init_library_transfer(self, cache_path, cover_dir, ui_path, staging_dir):
        self._library_import = LibraryImport(cache_path, cover_dir, ui_path)
        self._import_staging = Path(staging_dir)
        self._import_job = None
        self._import_state = {'status': 'idle', 'seq': 0, 'imported_count': 0,
                              'cover_count': 0, 'skipped_covers': 0, 'error': None}

    def enqueue_library_import(self, upload_id):
        """Import a staged library ZIP in the background; the file is removed
        afterwards.

        Raises:
            ValueError: invalid import identifier.
            RuntimeError: another import or metadata write is pending.
        """
        if not valid_import_id(upload_id):
            raise ValueError('invalid import identifier')
        if self._import_job is not None:
            raise RuntimeError('import already pending')
        refuse_if_metadata_write_pending(self, WRITES_BEFORE_LIBRARY_IMPORT)
        # Import neither reads the drive nor touches playback. An inserted CD keeps
        # the metadata already loaded until it is inserted again.
        path = self._import_staging / (upload_id + '.zip')

        def work():
            try:
                return self._library_import.apply(path)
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
        """The library state including the state of the last import."""
        snapshot = super().library_snapshot()
        snapshot['library']['transfer'] = copy.deepcopy(self._import_state)
        return snapshot


def export_installed(output_file):
    """Export the installed library (web service, read-only)."""
    return export_archive(output_file, cache_path=DEFAULT_DB_PATH, cover_dir=DEFAULT_COVER_DIR)


def main(argv=None):
    """Export from the command line, for example on a device without the web client."""
    import argparse
    parser = argparse.ArgumentParser(description='Export the CD library as a ZIP file (read-only).')
    parser.add_argument('--output', type=Path, required=True, help='ZIP file to create')
    parser.add_argument('--db', type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument('--covers', type=Path, default=DEFAULT_COVER_DIR)
    args = parser.parse_args(argv)
    try:
        with open(args.output, 'xb') as output_file:
            try:
                entries, covers = export_archive(output_file, cache_path=args.db,
                                                 cover_dir=args.covers)
            except ValueError:
                # Only this invocation's exclusively created file can be incomplete.
                args.output.unlink(missing_ok=True)
                raise
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Library export: {exc}\n')
    print(f'Exported {entries} CDs and {covers} covers to {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
