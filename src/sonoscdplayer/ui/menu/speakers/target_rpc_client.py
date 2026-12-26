"""Bounded single-attempt set-target request on the existing player socket.

Worker-only code. No GPIO, playback or Sonos calls. Never log UID.
"""
import json
import re
import socket

from sonoscdplayer.system import config_paths

DEFAULT_SOCKET = config_paths.PLAYER_CONTROL_SOCKET


def submit_playback_target(uid, *, members=None, socket_path=DEFAULT_SOCKET, timeout=60.0):
    """Send the speaker selection to the player service; True if it accepted.

    During playback a new coordinator restarts the track there, which can
    take as long as a PLAY; hence the long timeout.

    Raises:
        ValueError: invalid UID or members.
        RuntimeError: the player refused or did not answer.
    """
    if not isinstance(uid, str) or not uid or len(uid)>128:
        raise ValueError('invalid target')
    playback_target_request = {'command':'set-target','uid':uid}
    if members is not None:
        from sonoscdplayer.sonos.groups import normalize_members
        playback_target_request['members'] = sorted(normalize_members(uid, members))
    request = json.dumps(playback_target_request,separators=(',',':'))+'\n'
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(socket_path))
        sock.sendall(request.encode('utf-8'))
        response=bytearray()
        while b'\n' not in response and len(response)<=16384:
            chunk=sock.recv(4096)
            if not chunk:
                break
            response.extend(chunk)
    if b'\n' not in response or len(response)>16384:
        raise RuntimeError('invalid player response')
    reply=json.loads(response.split(b'\n',1)[0])
    if not isinstance(reply,dict) or reply.get('ok') is not True:
        reason = reply.get('error') if isinstance(reply, dict) else None
        raise RuntimeError(f'player rejected target: {reason or "no reason given"}')
    selection=reply.get('target_selection')
    if not isinstance(selection,dict) or selection.get('selected') is not True:
        raise RuntimeError('missing target acknowledgement')
    return True


_UID = re.compile(r'RINCON_[0-9A-Za-z]+')


def rejection_notice(reason):
    """Notice key for the reason the player gave when it refused a selection."""
    text = str(reason).lower()
    if 'not alone in its group' in text or 'member not standalone' in text:
        return 'status.target_grouped'
    if 'not stopped' in text or 'active transport' in text:
        return 'status.target_busy'
    if 'not found' in text or 'not discovered' in text or 'member discovery' in text:
        return 'status.target_not_found'
    return 'status.target_rejected'


def loggable(reason):
    """The reason without speaker UIDs, for the log."""
    return _UID.sub('<speaker>', str(reason))


def read_playback_target(*, socket_path=DEFAULT_SOCKET, timeout=2.0):
    """UIDs of the player's current (possibly restored) selection; read-only."""
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(socket_path))
        sock.sendall(b'{"command":"get-target"}\n')
        response=bytearray()
        while b'\n' not in response and len(response)<=16384:
            chunk=sock.recv(4096)
            if not chunk:
                break
            response.extend(chunk)
    if b'\n' not in response or len(response)>16384:
        raise RuntimeError('invalid player response')
    reply=json.loads(response.split(b'\n',1)[0])
    selection=reply.get('target_selection') if isinstance(reply,dict) else None
    if reply.get('ok') is not True or not isinstance(selection,dict):
        raise RuntimeError('player did not report a target')
    speakers=selection.get('speakers',[]) if selection.get('selected') is True else []
    if not isinstance(speakers,list) or not all(
            isinstance(uid,str) and uid and len(uid)<=128 for uid in speakers):
        raise RuntimeError('invalid target report')
    return frozenset(speakers)


def reset_disc(*, socket_path=DEFAULT_SOCKET, timeout=4.0):
    """Ask the player to forget the inserted CD's stored metadata."""
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(socket_path))
        sock.sendall(b'{"command":"reset-disc"}\n')
        response=bytearray()
        while b'\n' not in response and len(response)<=16384:
            chunk=sock.recv(4096)
            if not chunk:
                break
            response.extend(chunk)
    if b'\n' not in response or len(response)>16384:
        raise RuntimeError('invalid player response')
    reply=json.loads(response.split(b'\n',1)[0])
    if not isinstance(reply,dict) or reply.get('ok') is not True:
        raise RuntimeError('player rejected the reset')
    return True
