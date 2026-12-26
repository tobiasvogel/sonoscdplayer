"""Strict public projection of WEB-04a read-only CD library responses."""
from __future__ import annotations

from sonoscdplayer.metadata.library_index import MAX_PAGE_SIZE, clean_text, is_valid_disc_token
from sonoscdplayer.metadata.release_selection import valid_release_id


def _entry(player_entry, *, detail=False):
    if type(player_entry) is not dict or not is_valid_disc_token(player_entry.get('token')):
        return None
    count = player_entry.get('track_count')
    if count is not None and (type(count) is not int or not 1 <= count <= 99):
        return None
    updated = player_entry.get('updated_at')
    public_entry = {'token': player_entry['token'], 'album': clean_text(player_entry.get('album')),
                    'artist': clean_text(player_entry.get('artist')), 'track_count': count,
                    'cached': player_entry.get('cached') is True,
                    'updated_at': (updated if type(updated) is int
                                   and 0 <= updated <= 4102444800 else None),
                    'match_method': clean_text(player_entry.get('match_method'), 32),
                    'release_id': (player_entry.get('release_id')
                                   if valid_release_id(player_entry.get('release_id')) else None),
                    'confirmed_by_user': player_entry.get('confirmed_by_user') is True,
                    'manual_cover': player_entry.get('manual_cover') is True}
    if detail:
        tracks = player_entry.get('tracks')
        tracks_by_number = {}
        if isinstance(tracks, list):
            for track in tracks[:99]:
                if type(track) is dict and type(track.get('number')) is int:
                    track_number = track['number']
                    if 1 <= track_number <= (count or 99) and track_number not in tracks_by_number:
                        tracks_by_number[track_number] = {
                            'number': track_number, 'title': clean_text(track.get('title')),
                            'artist': clean_text(track.get('artist'))}
        if count is not None:
            public_entry['tracks'] = [
                tracks_by_number.get(track_number,
                                     {'number': track_number, 'title': None, 'artist': None})
                for track_number in range(1, count + 1)]
        else:
            public_entry['tracks'] = [tracks_by_number[track_number]
                                      for track_number in sorted(tracks_by_number)]
        fields = player_entry.get('manual_fields')
        public_entry['manual_fields'] = ([field for field in fields[:200]
                                          if type(field) is str and len(field) <= 24]
                                         if isinstance(fields, list) else [])
    return public_entry


def _manage(manage_state):
    """Whitelist the write result, never cache identity internals or SQLite errors."""
    if type(manage_state) is not dict:
        manage_state = {}
    status = manage_state.get('status')
    if status not in ('idle', 'saving', 'ready', 'error'):
        status = 'idle'
    seq = manage_state.get('seq')
    action = manage_state.get('action')
    if action not in ('edit', 'reset', 'clear-manual', 'delete'):
        action = None
    disc_token = (manage_state.get('token') if is_valid_disc_token(manage_state.get('token'))
                  else None)
    return {'status': status, 'seq': seq if type(seq) is int and 0 <= seq <= 1_000_000_000 else 0,
            'token': disc_token, 'action': action,
            'error': clean_text(manage_state.get('error'), 100)}



def _maintenance(maintenance_state):
    """Only bounded public usage statistics, never filesystem names."""
    if type(maintenance_state) is not dict:
        maintenance_state = {}
    status = maintenance_state.get('status')
    if status not in ('idle', 'working', 'ready', 'error'):
        status = 'idle'
    action = maintenance_state.get('action')
    if action not in ('stats', 'bulk-delete', 'clear-all', 'prune-auto'):
        action = None
    seq = maintenance_state.get('seq')
    changed = maintenance_state.get('changed_count')
    stats = maintenance_state.get('stats')
    public_stats = None
    if type(stats) is dict:
        limits = {'disc_count': 100000, 'auto_cover_count': 1000000,
                  'manual_cover_count': 1000000, 'unused_auto_count': 1000000,
                  'database_bytes': 2**50, 'cover_bytes': 2**50,
                  'unused_auto_bytes': 2**50, 'budget_bytes': 2**50}
        public_stats = {statistic_name: value if type(value) is int and 0 <= value <= bound else 0
                        for statistic_name, bound in limits.items()
                        for value in [stats.get(statistic_name)]}
    return {'status': status, 'action': action,
            'seq': seq if type(seq) is int and 0 <= seq <= 1_000_000_000 else 0,
            'changed_count': changed if type(changed) is int and 0 <= changed <= 1000000 else 0,
            'stats': public_stats, 'error': clean_text(maintenance_state.get('error'), 100)}
def _transfer(transfer_state):
    """Result of the last library import; counts and a known error key only."""
    if type(transfer_state) is not dict:
        transfer_state = {}
    status = transfer_state.get('status')
    if status not in ('idle', 'working', 'ready', 'error'):
        status = 'idle'
    def count(count_name):
        value = transfer_state.get(count_name)
        return value if type(value) is int and 0 <= value <= 1_000_000 else 0
    seq = transfer_state.get('seq')
    return {'status': status, 'seq': seq if type(seq) is int and 0 <= seq <= 1_000_000_000 else 0,
            'imported_count': count('imported_count'), 'cover_count': count('cover_count'),
            'skipped_covers': count('skipped_covers'),
            'error': clean_text(transfer_state.get('error'), 100)}


def public_library(response):
    """The player's library reply reduced to the fields the web client may show.

    Raises:
        ValueError: the player did not answer with a valid library state.
    """
    if type(response) is not dict or response.get('ok') is not True:
        raise ValueError('library unavailable')
    library_state = response.get('library')
    if type(library_state) is not dict:
        raise ValueError('missing library state')
    status = library_state.get('status')
    if status not in ('idle', 'loading', 'ready', 'error'):
        raise ValueError('invalid library state')
    entries = library_state.get('entries')
    detail = library_state.get('detail')
    offset, limit, total, seq = (library_state.get(field_name)
                                 for field_name in ('offset', 'limit', 'total', 'seq'))
    if type(offset) is not int or not 0 <= offset <= 100000:
        offset = 0
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
        limit = 20
    if type(total) is not int or not 0 <= total <= 100000:
        total = 0
    if type(seq) is not int or not 0 <= seq <= 1_000_000_000:
        seq = 0
    return {'ok': True, 'library': {'status': status,
            'query': clean_text(library_state.get('query'), 80) or '',
            'offset': offset, 'limit': limit, 'total': total, 'seq': seq,
            'entries': [public_entry for public_entry in (
                            _entry(row) for row in (entries[:MAX_PAGE_SIZE]
                                                    if isinstance(entries, list) else []))
                        if public_entry is not None],
            'detail': _entry(detail, detail=True) if detail is not None else None,
            'error': clean_text(library_state.get('error'), 100),
            'manage': _manage(library_state.get('manage')),
            'maintenance': _maintenance(library_state.get('maintenance')),
            'transfer': _transfer(library_state.get('transfer'))}}
