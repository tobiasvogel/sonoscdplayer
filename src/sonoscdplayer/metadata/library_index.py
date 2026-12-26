"""WEB-04a: read-only metadata library, never on the serialized player worker.

Entries come from the existing 'discs' cache and manual_metadata overrides.
For an override-only CD without a cached track list, unknown fields remain
unknown rather than being invented. Full TOCs, ISRCs, MCNs, paths and raw
database JSON are never returned to HTTP callers.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from threading import Lock

from sonoscdplayer.metadata.cache import DEFAULT_DB_PATH, DiscCache, has_manual_metadata_table
from sonoscdplayer.metadata.cover_store import DEFAULT_COVER_DIR
from sonoscdplayer.metadata.manual_edits import disc_token_from_identity
from sonoscdplayer.metadata.musicbrainz import DiscIdentity

PAGE_SIZE = 20
MAX_PAGE_SIZE = 40
MAX_QUERY = 80
MAX_OFFSET = 100000
MAX_LIBRARY_ROWS = 100000  # bounded work on a small SBC; report truncation


def clean_text(value, limit=160):
    """Printable text, trimmed and cut to ``limit`` characters; None if empty or
    not a string.
    """
    if type(value) is not str:
        return None
    value = ''.join(character for character in value if character.isprintable()).strip()
    return value[:limit] or None


def is_valid_disc_token(value):
    """True for a 32-digit lowercase hexadecimal disc token."""
    return (type(value) is str and len(value) == 32 and
            all(char in '0123456789abcdef' for char in value))


def validate_page(query='', offset=0, limit=PAGE_SIZE):
    """Check a library search and page.

    Returns:
        (query without surrounding spaces, offset, limit).

    Raises:
        ValueError: query too long or not printable, offset or limit out of range.
    """
    if (type(query) is not str or len(query) > MAX_QUERY or
            any(not character.isprintable() for character in query)):
        raise ValueError('invalid library search')
    if type(offset) is not int or not 0 <= offset <= MAX_OFFSET:
        raise ValueError('invalid library offset')
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
        raise ValueError('invalid library page size')
    return query.strip(), offset, limit


def _metadata(local_json):
    """Validate a cache row and whitelist its human-readable fields."""
    cached_metadata = json.loads(local_json)
    if type(cached_metadata) is not dict or type(cached_metadata.get('tracks')) is not list:
        raise ValueError('invalid library cache entry')
    source = cached_metadata['tracks']
    if not 1 <= len(source) <= 99:
        raise ValueError('invalid library track count')
    tracks = []
    for position, track_entry in enumerate(source, 1):
        if (type(track_entry) is not dict or type(track_entry.get('number')) is not int
                or track_entry['number'] != position):
            raise ValueError('invalid library tracks')
        tracks.append({'number': position, 'title': clean_text(track_entry.get('title')),
                       'artist': clean_text(track_entry.get('artist'))})
    return {'album': clean_text(cached_metadata.get('album')),
            'artist': clean_text(cached_metadata.get('artist')),
            'tracks': tracks}


class LibraryIndex:
    """Database access is read-only. Never triggers internet, drive or Sonos I/O."""

    def __init__(self, cache_path=DEFAULT_DB_PATH, cover_dir=DEFAULT_COVER_DIR):
        self.cache = DiscCache(cache_path)
        self.cover_dir = Path(cover_dir)

    def _entry(self, row, manual):
        disc_id, toc, local_json, release_id, method, confirmed, updated = row
        identity = DiscIdentity(disc_id, toc)
        cached = local_json is not None
        no_metadata = {'album': None, 'artist': None, 'tracks': []}
        disc_metadata = _metadata(local_json) if cached else no_metadata
        disc_token = disc_token_from_identity(identity)
        edits = {}
        if manual is not None:
            value = manual.get((disc_id, toc))
            if value:
                try:
                    candidate = json.loads(value)
                    if type(candidate) is dict:
                        edits = {field_name: value for field_name, value in candidate.items()
                                 if type(field_name) is str and type(value) is str and
                                 clean_text(value) is not None}
                except (ValueError, TypeError):
                    pass
        for field_name in ('album', 'artist'):
            if field_name in edits:
                disc_metadata[field_name] = clean_text(edits[field_name])
        tracks = disc_metadata['tracks']
        manual_fields = []
        for field_name, value in edits.items():
            if field_name in ('album', 'artist'):
                manual_fields.append(field_name)
            elif ':' in field_name:
                track_number_text, field = field_name.split(':', 1)
                if (track_number_text.isascii() and track_number_text.isdecimal() and
                        len(track_number_text) <= 2 and
                        str(int(track_number_text)) == track_number_text and
                        field in ('track_title', 'track_artist') and
                        1 <= int(track_number_text) <= 99 and
                        (not cached or int(track_number_text) <= len(tracks))):
                    track_number = int(track_number_text)
                    if not cached:
                        while len(tracks) < track_number:
                            tracks.append({'number': len(tracks) + 1, 'title': None, 'artist': None})
                    track_field = 'title' if field == 'track_title' else 'artist'
                    tracks[track_number - 1][track_field] = clean_text(value)
                    manual_fields.append(field_name)
        manually_covered = (self.cover_dir / ('manual-' + disc_token + '.jpg')).is_file()
        return {'token': disc_token, 'album': disc_metadata['album'],
                'artist': disc_metadata['artist'],
                'track_count': len(tracks) if cached else None,
                'cached': cached,
                'updated_at': updated if type(updated) is int and updated >= 0 else None,
                'match_method': clean_text(method, 32) if cached else 'manual',
                'release_id': release_id if type(release_id) is str and len(release_id) == 36 else None,
                'confirmed_by_user': confirmed == 1,
                'manual_fields': sorted(manual_fields), 'manual_cover': manually_covered,
                'tracks': tracks}

    @staticmethod
    def _manual_map(database):
        if not has_manual_metadata_table(database):
            return None
        return {(disc_id, toc): fields_json for disc_id, toc, fields_json in database.execute(
            'SELECT disc_id,toc,fields_json FROM manual_metadata')}

    def _entries(self):
        database = self.cache.connect()   # read-only SQLite URI and schema check
        if database is None:
            return
        try:
            manual = self._manual_map(database)
            cursor = database.execute('''SELECT disc_id,toc,local_json,release_id,match_method,
                                   confirmed_by_user,updated_at FROM discs
                                   ORDER BY updated_at DESC,disc_id,toc''')
            seen = set()
            count = 0
            for number, row in enumerate(cursor):
                if number >= MAX_LIBRARY_ROWS:
                    raise ValueError('library row limit exceeded')
                seen.add((row[0], row[1]))
                count += 1
                try:
                    yield self._entry(row, manual)
                except (ValueError, TypeError, KeyError, OSError, OverflowError):
                    # A damaged individual cache record never leaks raw DB data.
                    continue
            # Manual corrections can exist for a disc with no MusicBrainz match:
            # _safe_result only inserts 'discs' when it finds a release or GnuDB.
            for disc_id, toc in sorted(manual or {}):
                if (disc_id, toc) in seen:
                    continue
                count += 1
                if count > MAX_LIBRARY_ROWS:
                    raise ValueError('library row limit exceeded')
                try:
                    yield self._entry((disc_id, toc, None, None, None, 0, None), manual)
                except (ValueError, TypeError, KeyError, OSError, OverflowError):
                    continue
        finally:
            database.close()

    def page(self, *, query='', offset=0, limit=PAGE_SIZE):
        """One page of stored discs whose album, artist or tracks contain ``query``
        (ignoring case), without the track lists.
        """
        query, offset, limit = validate_page(query, offset, limit)
        wanted = query.casefold()
        total = 0
        entries = []
        for library_entry in self._entries():
            # Search only meaningful user-visible metadata (album, artist, tracks).
            tracks = library_entry['tracks']
            if wanted and not any(wanted in (value or '').casefold() for value in
                                  (library_entry['album'], library_entry['artist'],
                                   *(track_entry['title'] for track_entry in tracks),
                                   *(track_entry['artist'] for track_entry in tracks))):
                continue
            if offset <= total < offset + limit:
                entries.append({field_name: value for field_name, value in library_entry.items()
                                if field_name != 'tracks' and field_name != 'manual_fields'})
            total += 1
        return {'query': query, 'offset': offset, 'limit': limit,
                'total': total, 'entries': entries}

    def detail(self, disc_token):
        """The stored disc with this token, including its tracks.

        Raises:
            ValueError: invalid token or no such disc.
        """
        if not is_valid_disc_token(disc_token):
            raise ValueError('invalid library token')
        for entry in self._entries():
            if entry['token'] == disc_token:
                return entry
        raise ValueError('library entry not found')


class LibraryWorkflow:
    """Asynchronous mailbox: socket reads touch only bounded in-memory data."""

    def _init_library(self, cache_path, cover_dir):
        self._library_index = LibraryIndex(cache_path, cover_dir)
        self._library_gate = Lock()
        self._library_job = None
        self._library_state = {'status': 'idle', 'seq': 0, 'query': '', 'offset': 0,
                               'limit': PAGE_SIZE, 'total': 0, 'entries': [],
                               'detail': None, 'error': None}

    def enqueue_library(self, *, query='', offset=0, limit=PAGE_SIZE, disc_token=None):
        """Start reading a library page (or one disc with ``disc_token``) in the
        background; the result appears in ``library_snapshot()``.

        Raises:
            ValueError: invalid page or token.
            RuntimeError: a library request is still running.
        """
        if disc_token is None:
            query, offset, limit = validate_page(query, offset, limit)
            method, kwargs = self._library_index.page, dict(query=query, offset=offset, limit=limit)
        else:
            if not is_valid_disc_token(disc_token):
                raise ValueError('invalid library token')
            method, kwargs = self._library_index.detail, dict(disc_token=disc_token)
        if self._library_job is not None:
            raise RuntimeError('library request pending')
        with self._library_gate:
            self._library_state['status'] = 'loading'
            self._library_state['error'] = None
            self._library_state['seq'] += 1
            if disc_token is None:
                self._library_state.update(query=query, offset=offset, limit=limit,
                                           detail=None)
            else:
                self._library_state['detail'] = None
        self._library_job = (disc_token is not None, self._executor.submit(method, **kwargs))

    def _poll_library(self):
        if self._library_job is None or not self._library_job[1].done():
            return False
        detail, future = self._library_job
        self._library_job = None
        try:
            result = future.result()
        except Exception:
            with self._library_gate:
                self._library_state.update(status='error', error='metadata.error.library_unavailable')
                self._library_state['seq'] += 1
        else:
            with self._library_gate:
                if detail:
                    self._library_state['detail'] = result
                else:
                    self._library_state.update(result)
                self._library_state.update(status='ready', error=None)
                self._library_state['seq'] += 1
        return True

    def library_snapshot(self):
        """A copy of the library state for the ``library`` reply of the control socket."""
        with self._library_gate:
            return {'ok': True, 'library': copy.deepcopy(self._library_state)}
