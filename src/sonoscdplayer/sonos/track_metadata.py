"""Track information and album art for Sonos (DIDL-Lite), from disc metadata.

Pure functions: no network, no Sonos calls. The player passes the result to
``play_uri(meta=...)``. Metadata that arrives during playback is used from
the next track on; a running track is never restarted for it.
"""
from __future__ import annotations

from pathlib import Path
import re
from xml.sax.saxutils import escape

from requests.exceptions import (
    ConnectionError as RequestsConnectionError,
    Timeout as RequestsTimeout,
)

from sonoscdplayer.metadata.status_summary import track_entry

DEFAULT_ALBUM_PREFIX = 'CD: '
MAX_PREFIX = 24
COVER_PREFIX = '/cover/'
_COVER_NAME = re.compile(r'^[0-9a-f]{64}\.jpg$')
MAX_FIELD = 200


def album_prefix_from_config(settings) -> str:
    """[sonos] album_prefix in player.toml; empty string switches it off."""
    sonos = settings.get('sonos', {}) if isinstance(settings, dict) else {}
    if not isinstance(sonos, dict):
        raise ValueError('[sonos] must be a table')
    value = sonos.get('album_prefix', DEFAULT_ALBUM_PREFIX)
    if not isinstance(value, str) or len(value) > MAX_PREFIX or \
            any(not character.isprintable() for character in value):
        raise ValueError(f'sonos.album_prefix must be printable text, at most {MAX_PREFIX} characters')
    return value


def use_queue_from_config(settings) -> bool:
    """[sonos] use_queue (default true): play from the queue so the app shows artist/album."""
    sonos = settings.get('sonos', {}) if isinstance(settings, dict) else {}
    value = sonos.get('use_queue', True) if isinstance(sonos, dict) else True
    if type(value) is not bool:
        raise ValueError('sonos.use_queue must be true or false')
    return value


def cover_route(path) -> str | None:
    """URL path for a cached cover file (name = sha256 of the release id)."""
    if not isinstance(path, str) or not path:
        return None
    name = Path(path).name
    return COVER_PREFIX + name if _COVER_NAME.fullmatch(name) else None


def _field(value):
    if not isinstance(value, str):
        return None
    value = ''.join(character for character in value if character.isprintable()).strip()
    return value[:MAX_FIELD] or None


def _duration(seconds):
    if type(seconds) not in (int, float) or not 0 < seconds < 360000:
        return None
    total = int(seconds + 0.5)
    return f'{total // 3600}:{total // 60 % 60:02d}:{total % 60:02d}'


def track_didl(url, metadata, track, *, album_prefix=DEFAULT_ALBUM_PREFIX, cover_url=None,
               duration_seconds=None):
    """DIDL-Lite for one track, or None without metadata (plain play_uri then)."""
    if not isinstance(metadata, dict):
        return None
    entry = track_entry(metadata, track) or {}
    title = _field(entry.get('title')) or f'Track {track}'
    artist = _field(entry.get('artist')) or _field(metadata.get('artist'))
    album = _field(metadata.get('album'))
    if album is not None:
        album = (album_prefix or '') + album
    parts = [
        '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
        'xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/" '
        'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">',
        '<item id="-1" parentID="-1" restricted="true">',
        f'<dc:title>{escape(title)}</dc:title>',
    ]
    if artist:
        parts.append(f'<dc:creator>{escape(artist)}</dc:creator>')
        parts.append(f'<upnp:artist>{escape(artist)}</upnp:artist>')
    if album:
        parts.append(f'<upnp:album>{escape(album)}</upnp:album>')
    if cover_url:
        parts.append(f'<upnp:albumArtURI>{escape(cover_url)}</upnp:albumArtURI>')
    # Prefer the physical CD duration; external metadata is only a fallback.
    length = _duration(duration_seconds) or _duration(entry.get('duration_seconds'))
    duration = f' duration="{length}"' if length else ''
    parts += ['<upnp:class>object.item.audioItem.musicTrack</upnp:class>',
              f'<res protocolInfo="http-get:*:audio/wav:*"{duration}>{escape(url)}</res>',
              '</item></DIDL-Lite>']
    return ''.join(parts)


# ---- playing from the queue (the Sonos app shows artist and album only there) ----

def queue_allowed(player):
    """Only with plain play mode: shuffle/repeat would continue with the user's queue."""
    try:
        return player.play_mode == 'NORMAL'
    except Exception:
        return False


def didl_item(didl):
    """SoCo queue item for a DIDL-Lite string (for add_to_queue)."""
    from soco.data_structures_entry import from_didl_string
    return from_didl_string(didl)[0]


def queue_item_is_ours(player, position, url, *, propagate_read_errors=False):
    """True only if queue position (1-based) still holds exactly our stream.

    Observation callers may propagate transient network failures; cleanup
    callers default to refusing action when a read cannot be verified.
    """
    try:
        items = player.get_queue(start=position - 1, max_items=1)
        return bool(items) and getattr(items[0].resources[0], 'uri', None) == url
    except (TimeoutError, ConnectionError, RequestsTimeout, RequestsConnectionError):
        if propagate_read_errors:
            raise
        return False
    except Exception:
        return False


def remove_queue_item(player, entry):
    """Remove our entry (position, url) if it is still ours; never anything else."""
    if entry is None:
        return False
    position, url = entry
    if not queue_item_is_ours(player, position, url):
        return False
    try:
        player.remove_from_queue(position - 1)
        return True
    except Exception:
        return False


_OWN_STREAM_PATH = re.compile(r'/(?:session/(?P<session>[0-9a-f]{32})/)?track/[1-9][0-9]*\.wav')


def remove_stale_streams(player, origin, keep_session):
    """Remove queue entries of earlier sessions of our own track server.

    ``origin`` is our server as ``http://<ip>:<port>``. An entry counts as
    ours only if its address starts with that origin and its path is one of
    our track paths; entries of the session ``keep_session`` stay. After a
    network failure the player leaves its entries in the queue on purpose,
    and the Sonos app does not list such entries, so a user cannot remove
    them there. Every removal re-checks the position first; read errors end
    the sweep without touching anything else.

    Returns:
        Number of entries removed.
    """
    prefix = origin.rstrip('/')
    stale = []
    start = 0
    try:
        while True:
            page = player.get_queue(start=start, max_items=100)
            for offset, queue_entry in enumerate(page or ()):
                resources = getattr(queue_entry, 'resources', None) or ()
                uri = getattr(resources[0], 'uri', None) if resources else None
                if not isinstance(uri, str) or not uri.startswith(prefix + '/'):
                    continue
                match = _OWN_STREAM_PATH.fullmatch(uri[len(prefix):])
                if match and match.group('session') != keep_session:
                    stale.append((start + offset + 1, uri))
            if not page or len(page) < 100:
                break
            start += len(page)
    except Exception:
        return 0
    removed = 0
    for entry in reversed(stale):           # last first: positions stay valid
        if remove_queue_item(player, entry):
            removed += 1
    return removed


def playing_from_queue(player, *, propagate_read_errors=False):
    """True if the speaker currently plays from its Sonos queue.

    Observation callers may propagate transient network failures; cleanup
    callers default to refusing action when a read cannot be verified.
    """
    try:
        uri = player.avTransport.GetMediaInfo([('InstanceID', 0)])['CurrentURI']
    except (TimeoutError, ConnectionError, RequestsTimeout, RequestsConnectionError):
        if propagate_read_errors:
            raise
        return False
    except Exception:
        return False
    return isinstance(uri, str) and uri.startswith('x-rincon-queue:')


def play_queue_position(player, position):
    """Play the 1-based queue ``position`` of ``player`` (a coordinator).

    SoCo's ``play_from_queue`` first sets the queue as transport source and
    only then seeks. When the queue already is the source (our block is
    playing or paused, or a paused user queue), that first step makes Sonos
    jump to the queue's first entry and fetch it before the seek arrives;
    for our disc the track server then starts reading the wrong track. So
    seek directly when the speaker already plays from its own queue.
    """
    uid = getattr(player, 'uid', None)
    try:
        uri = player.avTransport.GetMediaInfo([('InstanceID', 0)])['CurrentURI']
    except (AttributeError, KeyError, TypeError):
        uri = None              # no media info available: take the long way
    if isinstance(uid, str) and isinstance(uri, str) and uri.startswith(f'x-rincon-queue:{uid}#'):
        player.avTransport.Seek([('InstanceID', 0), ('Unit', 'TRACK_NR'),
                                 ('Target', position)])
        player.play()
    else:
        player.play_from_queue(position - 1)


def remove_queue_block(player, block):
    """Remove our disc block, last entry first; only entries that are still ours."""
    if not block:
        return 0
    removed = 0
    first, urls = block['first'], block['urls']
    for offset in range(len(urls) - 1, -1, -1):
        if remove_queue_item(player, (first + offset, urls[offset])):
            removed += 1
    return removed
