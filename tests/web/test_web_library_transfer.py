"""HTTP export/import of the CD library: the web service never writes the library."""
import io
import json
from http.server import ThreadingHTTPServer
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

import pytest

from sonoscdplayer.metadata import library_transfer
from sonoscdplayer.metadata.cache import DiscCache
from sonoscdplayer.metadata.local_metadata import LocalDiscMetadata, LocalTrackMetadata
from sonoscdplayer.metadata.musicbrainz import DiscIdentity
from sonoscdplayer.web.library_projection import public_library
from sonoscdplayer.web.server import make_handler
from sonoscdplayer.web.state import WebPreferences


class Player:
    def __init__(self, ok=True):
        self.ok, self.requests, self.staged = ok, [], []

    def request(self, payload, timeout):
        self.requests.append(payload)
        if payload.get('command') == 'library-import':
            self.staged.append(payload['upload_id'])
            return {'ok': self.ok, 'import_seq': 5}
        return {'ok': True}


@pytest.fixture
def server(tmp_path, monkeypatch):
    db = tmp_path / 'metadata.sqlite3'
    covers = tmp_path / 'covers'
    covers.mkdir()
    DiscCache(db).put(DiscIdentity('A' * 27 + '-', '1 1 20000 150'), LocalDiscMetadata(
        'Album', 'Artist', (LocalTrackMetadata(1, 200.0, 'Song'),), 'absent'))
    monkeypatch.setattr(library_transfer, 'DEFAULT_DB_PATH', db)
    monkeypatch.setattr(library_transfer, 'DEFAULT_COVER_DIR', covers)
    state = tmp_path / 'state'
    state.mkdir()
    player = Player()
    http = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(player, WebPreferences(state)))
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    yield http, player, state
    http.shutdown()
    http.server_close()
    thread.join(timeout=3)


def test_export_downloads_a_zip_without_player(server):
    http, player, _ = server
    with urlopen(f'http://127.0.0.1:{http.server_port}/api/library/export', timeout=5) as reply:
        assert reply.headers['Content-Type'] == 'application/zip'
        assert 'attachment; filename="sonoscdplayer-library-' in reply.headers['Content-Disposition']
        data = reply.read()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document = json.loads(archive.read('library.json'))
    assert [entry['local']['album'] for entry in document['entries']] == ['Album']
    assert player.requests == []


def post(port, body, kind='application/zip'):
    request = Request(f'http://127.0.0.1:{port}/api/library/import', data=body, method='POST',
                      headers={'Content-Type': kind})
    with urlopen(request, timeout=5) as reply:
        return reply.status, json.load(reply)


def test_import_stages_file_for_player_only(server):
    http, player, state = server
    assert post(http.server_port, b'PK zip bytes') == (202, {'ok': True, 'queued': True, 'seq': 5})
    upload = player.staged[0]
    staged = state / 'library-import' / (upload + '.zip')
    assert staged.read_bytes() == b'PK zip bytes'  # the player deletes it after reading
    assert staged.stat().st_mode & 0o777 == 0o600


def test_rejected_import_deletes_staged_file(server):
    http, player, state = server
    player.ok = False
    with pytest.raises(HTTPError) as exc:
        post(http.server_port, b'PK zip bytes')
    assert exc.value.code == 409
    assert list((state / 'library-import').iterdir()) == []


def test_import_requires_zip_body_and_same_origin(server):
    http, player, _ = server
    with pytest.raises(HTTPError) as exc:
        post(http.server_port, b'{}', 'application/json')
    assert exc.value.code == 415
    request = Request(f'http://127.0.0.1:{http.server_port}/api/library/import', data=b'PK',
                      method='POST', headers={'Content-Type': 'application/zip',
                                              'Origin': 'http://evil.example'})
    with pytest.raises(HTTPError) as exc:
        urlopen(request, timeout=5)
    assert exc.value.code == 403
    assert player.requests == []


def test_projection_publishes_only_counts_and_error_key():
    reply = public_library({'ok': True, 'library': {
        'status': 'ready', 'entries': [], 'transfer': {
            'status': 'ready', 'seq': 3, 'imported_count': 7, 'cover_count': 2,
            'skipped_covers': 1, 'error': None, 'path': '/var/lib/secret'}}})
    assert reply['library']['transfer'] == {'status': 'ready', 'seq': 3, 'imported_count': 7,
                                            'cover_count': 2, 'skipped_covers': 1, 'error': None}
