"""The shared client for the player's control socket."""
import json
import socket
import tempfile
import threading
from pathlib import Path

import pytest

from sonoscdplayer.system.player_socket import PlayerReplyError, request_player


def serve_once(reply_bytes):
    """A one-shot fake player; returns (socket path, received requests, thread)."""
    directory = tempfile.mkdtemp()
    path = str(Path(directory) / 'control.sock')
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(1)
    received = []

    def answer():
        connection, _ = server.accept()
        with connection, server:
            request_line = bytearray()
            while b'\n' not in request_line:
                block = connection.recv(1024)
                if not block:
                    break
                request_line.extend(block)
            received.append(json.loads(request_line.split(b'\n', 1)[0]))
            connection.sendall(reply_bytes)

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    return path, received, thread


def test_one_request_one_reply():
    path, received, thread = serve_once(b'{"ok": true, "state": {}}\n')
    reply = request_player({'command': 'status'}, socket_path=path, timeout_seconds=2)
    thread.join(2)
    assert reply == {'ok': True, 'state': {}}
    assert received == [{'command': 'status'}]


@pytest.mark.parametrize('reply_bytes, message', [
    (b'{"ok": true', 'incomplete'),
    (b'x' * 300 + b'\n', 'too long'),
    (b'not json\n', 'not JSON'),
    (b'[1, 2]\n', 'not a JSON object'),
])
def test_broken_replies_raise_player_reply_error(reply_bytes, message):
    path, _, thread = serve_once(reply_bytes)
    with pytest.raises(PlayerReplyError, match=message):
        request_player({'command': 'status'}, socket_path=path, timeout_seconds=2,
                       max_reply_bytes=200)
    thread.join(2)


def test_missing_socket_raises_oserror():
    with pytest.raises(OSError):
        request_player({'command': 'status'}, socket_path='/nonexistent/control.sock',
                       timeout_seconds=0.5)
