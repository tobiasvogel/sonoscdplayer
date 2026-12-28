"""Ask the player service over its control socket: one JSON line out, one back.

The display, the buttons, the LEDs, the web server and the command line all
talk to the player this way. Each caller says how long it may wait and how
large a reply it accepts. Standard library only.
"""
import json
import socket
import time

from sonoscdplayer.system.config_paths import PLAYER_CONTROL_SOCKET

#: Enough for the full status (state snapshot with metadata of the current CD).
DEFAULT_MAX_REPLY_BYTES = 65536
RECEIVE_BLOCK_BYTES = 4096


class PlayerReplyError(ValueError):
    """The player's reply was missing, cut off, too long or not a JSON object."""


def request_player(request, *, timeout_seconds, socket_path=PLAYER_CONTROL_SOCKET,
                   connect_timeout_seconds=None, max_reply_bytes=DEFAULT_MAX_REPLY_BYTES):
    """Send ``request`` (a dict) and return the reply dict.

    ``connect_timeout_seconds`` limits connecting and sending (default: the
    same as ``timeout_seconds``); ``timeout_seconds`` is the whole time the
    reply may take after the request was sent. Raises OSError (TimeoutError
    included) when the player cannot be reached or does not answer in time,
    PlayerReplyError for a broken reply.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout_seconds if connect_timeout_seconds is None
                              else connect_timeout_seconds)
        connection.connect(str(socket_path))
        # Use the UTF-8 wire format that the web client measures before sending.
        connection.sendall(json.dumps(request, ensure_ascii=False,
                                      separators=(',', ':')).encode('utf-8') + b'\n')
        reply_deadline = time.monotonic() + timeout_seconds
        reply_bytes = bytearray()
        while b'\n' not in reply_bytes:
            if len(reply_bytes) > max_reply_bytes:
                raise PlayerReplyError('player reply too long')
            remaining_seconds = reply_deadline - time.monotonic()
            if remaining_seconds <= 0:
                raise TimeoutError('player reply deadline exceeded')
            connection.settimeout(remaining_seconds)
            block = connection.recv(RECEIVE_BLOCK_BYTES)
            if not block:
                raise PlayerReplyError('incomplete player reply')
            reply_bytes.extend(block)
    reply_line = reply_bytes.split(b'\n', 1)[0]
    if len(reply_line) > max_reply_bytes:
        raise PlayerReplyError('player reply too long')
    try:
        reply = json.loads(reply_line)
    except ValueError as exc:
        raise PlayerReplyError('player reply is not JSON') from exc
    if not isinstance(reply, dict):
        raise PlayerReplyError('player reply is not a JSON object')
    return reply
