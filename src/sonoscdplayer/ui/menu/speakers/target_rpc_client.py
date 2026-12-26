"""Bounded single-attempt set-target request on the existing player socket.

Worker-only code. No GPIO, playback or Sonos calls. Never log UID.
"""
from sonoscdplayer.system import config_paths
from sonoscdplayer.system.player_socket import PlayerReplyError, request_player

DEFAULT_SOCKET = config_paths.PLAYER_CONTROL_SOCKET
REPLY_LIMIT_BYTES = 16384


def _player_reply(request, *, socket_path, timeout):
    """The player's reply dict; RuntimeError for a missing or broken reply."""
    try:
        return request_player(request, timeout_seconds=timeout, socket_path=socket_path,
                              max_reply_bytes=REPLY_LIMIT_BYTES)
    except PlayerReplyError as exc:
        raise RuntimeError('invalid player response') from exc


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
    reply = _player_reply(playback_target_request, socket_path=socket_path, timeout=timeout)
    if reply.get('ok') is not True:
        reason = reply.get('error')
        raise RuntimeError(f'player rejected target: {reason or "no reason given"}')
    selection=reply.get('target_selection')
    if not isinstance(selection,dict) or selection.get('selected') is not True:
        raise RuntimeError('missing target acknowledgement')
    return True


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


def read_playback_target(*, socket_path=DEFAULT_SOCKET, timeout=2.0):
    """UIDs of the player's current (possibly restored) selection; read-only."""
    reply = _player_reply({'command': 'get-target'}, socket_path=socket_path, timeout=timeout)
    selection=reply.get('target_selection')
    if reply.get('ok') is not True or not isinstance(selection,dict):
        raise RuntimeError('player did not report a target')
    speakers=selection.get('speakers',[]) if selection.get('selected') is True else []
    if not isinstance(speakers,list) or not all(
            isinstance(uid,str) and uid and len(uid)<=128 for uid in speakers):
        raise RuntimeError('invalid target report')
    return frozenset(speakers)


def reset_disc(*, socket_path=DEFAULT_SOCKET, timeout=4.0):
    """Ask the player to forget the inserted CD's stored metadata."""
    reply = _player_reply({'command': 'reset-disc'}, socket_path=socket_path, timeout=timeout)
    if reply.get('ok') is not True:
        raise RuntimeError('player rejected the reset')
    return True
