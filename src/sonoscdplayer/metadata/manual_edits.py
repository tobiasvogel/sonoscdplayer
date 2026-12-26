"""Persistent, per-field manual metadata corrections for one validated disc.

Entries are keyed by MusicBrainz disc ID AND complete TOC, using a new table
in the existing SQLite database. This leaves the established v1 cache schema
and its migration guarantees intact. All I/O must run on the metadata worker,
never on the serialized player/control worker.
"""
from __future__ import annotations

import hashlib
import json

from sonoscdplayer.metadata.cache import (DiscCache, create_manual_metadata_table,
                                          has_manual_metadata_table)

FIELDS = frozenset(('album', 'artist', 'track_title', 'track_artist'))
MAX_TEXT = 160


def disc_token_from_identity(identity):
    """Opaque, disc-and-TOC-qualified token used to reject stale browser edits."""
    return hashlib.sha256((identity.disc_id + '\0' + identity.toc).encode()).hexdigest()[:32]


def validate_edit(field, track, value):
    """Validate a single user edit; None means remove that manual override."""
    if type(field) is not str or field not in FIELDS:
        raise ValueError('invalid metadata field')
    if field.startswith('track_'):
        if type(track) is not int or not 1 <= track <= 99:
            raise ValueError('track number required')
    elif track is not None:
        raise ValueError('track is only accepted for track fields')
    if value is not None:
        if type(value) is not str or not value.strip() or len(value) > MAX_TEXT or any(
                not char.isprintable() for char in value):
            raise ValueError('invalid metadata text')
        value = value.strip()
    return field, track, value


def _manual_field_key(field, track):
    return field if track is None else f'{track}:{field}'


def _are_valid_manual_fields(stored_fields):
    if not isinstance(stored_fields, dict) or len(stored_fields) > 200:
        return False
    for manual_field_key, value in stored_fields.items():
        if not isinstance(manual_field_key, str):
            return False
        try:
            if ':' in manual_field_key:
                track_number_text, field = manual_field_key.split(':', 1)
                if (not track_number_text.isascii() or not track_number_text.isdecimal()
                        or str(int(track_number_text)) != track_number_text):
                    return False
                validate_edit(field, int(track_number_text), value)
            else:
                validate_edit(manual_field_key, None, value)
        except (TypeError, ValueError):
            return False
        if value is None:
            return False
    return True


class ManualEdits:
    """Store protected field values in SQLite, alongside the existing cache."""

    def __init__(self, path):
        self.cache = DiscCache(path)

    def get(self, identity):
        """The manual corrections of this disc as ``{field key: value}``; empty if
        there are none.

        Raises:
            ValueError: the stored entry is invalid.
        """
        database = self.cache.connect()
        if database is None:
            return {}
        try:
            if not has_manual_metadata_table(database):
                return {}
            found = database.execute('''SELECT fields_json FROM manual_metadata
                                  WHERE disc_id=? AND toc=?''',
                                     (identity.disc_id, identity.toc)).fetchone()
        finally:
            database.close()
        if found is None:
            return {}
        try:
            value = json.loads(found[0])
        except (TypeError, ValueError) as exc:
            raise ValueError('invalid manual metadata entry') from exc
        if not _are_valid_manual_fields(value):
            raise ValueError('invalid manual metadata entry')
        return value

    def set(self, identity, *, field, track=None, value=None, is_still_current=lambda: True):
        """Save or clear (``value=None``) one manual correction in one transaction.

        Raises:
            ValueError: invalid field, track or value, or the disc changed.
        """
        field, track, value = validate_edit(field, track, value)
        if not is_still_current():
            raise ValueError('disc changed before manual edit')
        database = self.cache.connect(write=True)
        try:
            database.execute('BEGIN IMMEDIATE')
            create_manual_metadata_table(database)
            row = database.execute('''SELECT fields_json FROM manual_metadata
                                WHERE disc_id=? AND toc=?''',
                                   (identity.disc_id, identity.toc)).fetchone()
            fields = json.loads(row[0]) if row else {}
            if not _are_valid_manual_fields(fields):
                raise ValueError('invalid manual metadata entry')
            manual_field_key = _manual_field_key(field, track)
            if value is None:
                fields.pop(manual_field_key, None)
            else:
                fields[manual_field_key] = value
            if fields:
                database.execute('''INSERT INTO manual_metadata (disc_id,toc,fields_json)
                    VALUES (?,?,?) ON CONFLICT(disc_id,toc)
                    DO UPDATE SET fields_json=excluded.fields_json''',
                    (identity.disc_id, identity.toc, json.dumps(fields, ensure_ascii=False)))
            else:
                database.execute('DELETE FROM manual_metadata WHERE disc_id=? AND toc=?',
                                 (identity.disc_id, identity.toc))
            if not is_still_current():
                raise ValueError('disc changed during manual edit')
            database.commit()
            return fields
        except Exception:
            database.rollback()
            raise
        finally:
            database.close()

    def delete(self, identity):
        """Reset-disc removes manual corrections too, without touching other CDs."""
        database = self.cache.connect()
        if database is None:
            return False
        try:
            if not has_manual_metadata_table(database):
                return False
        finally:
            database.close()
        database = self.cache.connect(write=True)
        try:
            with database:
                result = database.execute('DELETE FROM manual_metadata WHERE disc_id=? AND toc=?',
                                          (identity.disc_id, identity.toc))
            return result.rowcount > 0
        finally:
            database.close()


def apply_edits(snapshot, edits):
    """Overlay stored corrections last, including over CD-TEXT and MusicBrainz.

    Makes fresh nested objects; raw cached/automatic metadata stays unchanged.
    """
    if not isinstance(snapshot, dict):
        return snapshot
    automatic = snapshot.get('_automatic')
    if not isinstance(automatic, dict):
        automatic = {field_name: value for field_name, value in snapshot.items()
                     if field_name not in ('manual_fields', '_automatic')}
    result = dict(automatic)
    result['_automatic'] = automatic
    rows = [dict(row) for row in automatic.get('tracks', ())]
    changed = []
    for manual_field_key, value in edits.items():
        if not isinstance(value, str):
            continue
        if manual_field_key in ('album', 'artist'):
            result[manual_field_key] = value
            changed.append(manual_field_key)
        elif ':' in manual_field_key:
            track_number_text, field = manual_field_key.split(':', 1)
            if field not in ('track_title', 'track_artist'):
                continue
            number = int(track_number_text)
            row = next((track_row for track_row in rows if track_row.get('number') == number), None)
            if row is not None:
                row['title' if field == 'track_title' else 'artist'] = value
                changed.append(manual_field_key)
    result['tracks'] = rows
    result['edit_seq'] = snapshot.get('edit_seq', 0)
    result['manual_fields'] = sorted(changed)
    if changed:
        result['metadata_source'] = 'manual'
    return result
