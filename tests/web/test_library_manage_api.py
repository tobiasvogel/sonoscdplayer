"""WEB-04b: validate the HTTP boundary and do not leak private cache state."""
import pytest

from sonoscdplayer.web.player_client import library_manage_payload
from sonoscdplayer.web.library_projection import public_library


def test_library_manage_payload_whitelist():
    token = 'a' * 32
    assert library_manage_payload({'token': token, 'action': 'edit',
                                   'changes': [{'field':'album', 'value':'Neuer Titel'}]}) == {
        'command': 'library-manage', 'token': token, 'action': 'edit',
        'changes': [{'field': 'album', 'value': 'Neuer Titel'}]}
    assert library_manage_payload({'token': token, 'action': 'reset'}) == {
        'command': 'library-manage', 'token': token, 'action': 'reset'}
    with pytest.raises(ValueError):
        library_manage_payload({'token': token, 'action': 'delete', 'path':'/private'})
    with pytest.raises(ValueError):
        library_manage_payload({'token': token, 'action': 'delete', 'changes': []})


def test_unicode_edit_reaches_player_within_checked_byte_limit():
    from io import BytesIO
    from unittest.mock import Mock, patch

    from sonoscdplayer.player.service import read_request
    from sonoscdplayer.web.player_client import PlayerClient

    payload = library_manage_payload({
        'token': 'a' * 32, 'action': 'edit',
        'changes': [{'field': 'track_title', 'track': number, 'value': '𝄞' * 100}
                    for number in range(1, 5)]})
    with patch('sonoscdplayer.system.player_socket.socket.socket') as create:
        connection = create.return_value.__enter__.return_value
        connection.recv.return_value = b'{"ok":true}\n'
        assert PlayerClient('control.sock').request(payload) == {'ok': True}
    wire = BytesIO(connection.sendall.call_args.args[0])
    assert read_request(Mock(recv=wire.read)) == payload


def test_library_manage_projection_public_fields_only():
    token = 'b' * 32
    original = {'ok': True, 'library': {
        'status': 'ready', 'entries': [], 'seq': 1,
        'manage': {'status': 'ready', 'seq': 2, 'token': token,
                   'action': 'edit', 'error': None, 'raw_path': '/private'},
    }}
    result = public_library(original)
    assert result['library']['manage'] == {
        'status': 'ready', 'seq': 2, 'token': token, 'action': 'edit', 'error': None}
    assert '/private' not in str(result)
