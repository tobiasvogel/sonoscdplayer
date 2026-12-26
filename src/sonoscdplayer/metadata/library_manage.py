"""WEB-04b: disc-qualified edits and removal of *stored* metadata only.

All SQLite operations run on MetadataWorker's existing executor. An opaque
browser token is resolved against existing discs and manual_metadata rows;
raw disc IDs and TOCs never cross the player/HTTP boundary. Cover files are
independent and deliberately left untouched (cover management is separate).
"""
from __future__ import annotations

import copy
import json

from sonoscdplayer.metadata.cache import (DiscCache, create_manual_metadata_table,
                                          has_manual_metadata_table)
from sonoscdplayer.metadata.library_index import MAX_LIBRARY_ROWS, is_valid_disc_token, _metadata
from sonoscdplayer.metadata.manual_edits import (_are_valid_manual_fields, disc_token_from_identity,
                                                 validate_edit)
from sonoscdplayer.metadata.musicbrainz import DiscIdentity
from sonoscdplayer.metadata.pending_writes import (WRITES_BEFORE_LIBRARY_EDIT,
                                                   refuse_if_metadata_write_pending)

MAX_EDIT_FIELDS = 4


def validate_manage(disc_token, action, changes=None):
    """Validate a bounded, single-transaction offline library operation."""
    if not is_valid_disc_token(disc_token):
        raise ValueError('invalid library token')
    if action not in ('edit', 'reset', 'clear-manual', 'delete') or type(action) is not str:
        raise ValueError('invalid library action')
    if action != 'edit':
        if changes is not None:
            raise ValueError('unexpected edit fields')
        return disc_token, action, ()
    if type(changes) is not list or not 1 <= len(changes) <= MAX_EDIT_FIELDS:
        raise ValueError('invalid number of field edits')
    fields, seen = [], set()
    for change in changes:
        if type(change) is not dict or not {'field', 'value'} <= set(change) or set(change) - {'field', 'track', 'value'}:
            raise ValueError('invalid edit item')
        field, track, value = validate_edit(change['field'], change.get('track'), change['value'])
        if (field, track) in seen:
            raise ValueError('duplicate edit field')
        seen.add((field, track))
        fields.append((field, track, value))
    return disc_token, action, tuple(fields)


class StoredLibraryManager:
    """Transactional edits to existing cache rows, never CD or Sonos I/O."""

    def __init__(self, cache_path):
        self.cache = DiscCache(cache_path)

    def _identity(self, disc_token):
        database = self.cache.connect()  # Read-only. Never create records on bad input.
        if database is None:
            raise ValueError('library entry not found')
        try:
            # Manual-only discs need the same lookup as normal cache entries.
            has_manual = has_manual_metadata_table(database)
            sql = ('SELECT disc_id,toc FROM discs UNION SELECT disc_id,toc FROM manual_metadata'
                   if has_manual else 'SELECT disc_id,toc FROM discs')
            for row_index, (disc_id, toc) in enumerate(database.execute(sql)):
                if row_index >= MAX_LIBRARY_ROWS:
                    raise ValueError('library row limit exceeded')
                identity = DiscIdentity(disc_id, toc)
                if disc_token_from_identity(identity) == disc_token:
                    return identity
        finally:
            database.close()
        raise ValueError('library entry not found')

    def apply(self, *, disc_token, action, changes=()):
        """Resolve a live stored identity and mutate only its exact database key."""
        identity = self._identity(disc_token)
        database = self.cache.connect(write=True)
        try:
            database.execute('BEGIN IMMEDIATE')
            row = database.execute('SELECT local_json FROM discs WHERE disc_id=? AND toc=?',
                                   (identity.disc_id, identity.toc)).fetchone()
            has_manual = has_manual_metadata_table(database)
            manual_row = (database.execute(
                              'SELECT fields_json FROM manual_metadata WHERE disc_id=? AND toc=?',
                              (identity.disc_id, identity.toc)).fetchone()
                          if has_manual else None)
            if row is None and manual_row is None:
                raise ValueError('library entry no longer exists')
            if action == 'edit':
                # A track edit must refer to a real cached track, or an existing
                # manual-only track. Never create fictitious tracks for old CDs.
                stored_track_count = len(_metadata(row[0])['tracks']) if row else None
                manual_fields = json.loads(manual_row[0]) if manual_row else {}
                if not _are_valid_manual_fields(manual_fields):
                    raise ValueError('invalid stored manual edits')
                for field, track, value in changes:
                    if track is not None and not (track <= stored_track_count
                                                  if stored_track_count is not None else
                                                  any(manual_field_key.startswith(str(track) + ':')
                                                      for manual_field_key in manual_fields)):
                        raise ValueError('track not in stored CD')
                    manual_field_key = field if track is None else f'{track}:{field}'
                    if value is None:
                        manual_fields.pop(manual_field_key, None)
                    else:
                        manual_fields[manual_field_key] = value
                if manual_fields:
                    create_manual_metadata_table(database)
                    database.execute('''INSERT INTO manual_metadata(disc_id,toc,fields_json)
                        VALUES (?,?,?)
                        ON CONFLICT(disc_id,toc) DO UPDATE SET fields_json=excluded.fields_json''',
                        (identity.disc_id, identity.toc,
                         json.dumps(manual_fields, ensure_ascii=False)))
                elif manual_row is not None:
                    database.execute('DELETE FROM manual_metadata WHERE disc_id=? AND toc=?',
                                     (identity.disc_id, identity.toc))
            elif action == 'reset':
                # Forget automatic/confirmed release cache, but keep protected
                # text corrections. A fresh lookup occurs at next insertion.
                database.execute('DELETE FROM discs WHERE disc_id=? AND toc=?',
                                 (identity.disc_id, identity.toc))
            elif action == 'clear-manual':
                # Remove only protected text corrections, not cached releases.
                if has_manual:
                    database.execute('DELETE FROM manual_metadata WHERE disc_id=? AND toc=?',
                                     (identity.disc_id, identity.toc))
            elif action == 'delete':
                # Delete only metadata/overrides for this CD. Release-shared and
                # manual cover files remain; cover cleanup is a separate action.
                database.execute('DELETE FROM discs WHERE disc_id=? AND toc=?',
                                 (identity.disc_id, identity.toc))
                if has_manual:
                    database.execute('DELETE FROM manual_metadata WHERE disc_id=? AND toc=?',
                                     (identity.disc_id, identity.toc))
            else:
                raise ValueError('invalid library action')
            database.commit()
        except Exception:
            database.rollback()
            raise
        finally:
            database.close()
        return {'token': disc_token, 'action': action}


class LibraryManageWorkflow:
    """Nonblocking mailbox for one active library write, with result polling."""

    def _init_library_manage(self, cache_path):
        self._library_manager = StoredLibraryManager(cache_path)
        self._library_manage_job = None
        self._library_manage_state = {'status': 'idle', 'seq': 0, 'token': None,
                                      'action': None, 'error': None}

    def enqueue_library_manage(self, *, disc_token, action, changes=None):
        """Start an edit, reset or delete of a stored disc in the background; the
        inserted disc is edited with the current metadata editor instead.

        Raises:
            ValueError: invalid request or the disc is the inserted one.
            RuntimeError: another library edit or metadata write is pending.
        """
        disc_token, action, changes = validate_manage(disc_token, action, changes)
        if self._library_manage_job is not None:
            raise RuntimeError('library edit still pending')
        refuse_if_metadata_write_pending(self, WRITES_BEFORE_LIBRARY_EDIT)
        # WEB-03 is the sole editor for the inserted disc. An offline edit
        # cannot race its current metadata snapshot or ongoing playback.
        if self._last_toc is not None:
            try:
                inserted_disc_token = disc_token_from_identity(self._identify(self._last_toc))
            except Exception as exc:
                raise ValueError('current disc identity unavailable') from exc
            if inserted_disc_token == disc_token:
                raise ValueError('inserted disc must use the current metadata editor')
        self._library_manage_state.update(status='saving', token=disc_token,
                                          action=action, error=None)
        self._library_manage_state['seq'] += 1
        self._library_manage_job = self._executor.submit(self._library_manager.apply,
                                                          disc_token=disc_token, action=action,
                                                          changes=changes)

    def _poll_library_manage(self):
        future = self._library_manage_job
        if future is None or not future.done():
            return False
        self._library_manage_job = None
        try:
            result = future.result()
        except Exception:
            # Never expose SQLite paths or internal identities to the browser.
            self._library_manage_state.update(status='error',
                error='metadata.error.library_edit_failed')
        else:
            self._library_manage_state.update(status='ready', error=None)
            # A disc may have been inserted while the queued change was saved.
            # Re-read in that case; never leave a stale on-screen snapshot.
            toc = self._last_toc
            if toc is not None:
                try:
                    same_disc = disc_token_from_identity(self._identify(toc)) == result['token']
                except Exception:
                    same_disc = False
                if same_disc:
                    self._result = None
                    self._pending = self._pending_toc = None
                    self._submit(toc)
        self._library_manage_state['seq'] += 1
        return True

    def library_snapshot(self):
        """The library state including the state of the last library edit."""
        answer = super().library_snapshot()
        answer['library']['manage'] = copy.deepcopy(self._library_manage_state)
        return answer
