"""Pure policy for the physical PLAY/PAUSE button.

This module has no GPIO, socket, or Sonos access. It only authorizes a
candidate command from fresh player snapshots; the player remains the
authority and repeats its live Sonos ownership checks.
"""


def plan_playpause(status, playback_target_reply):
    """Return one candidate command, or None (fail closed).

    status is the player's cached status RPC response.
    target is a separate get-target response. No UID is read or
    included in the command. Callers must not issue commands when either
    read failed, timed out, or returned malformed/incomplete information.

    A planned command is NOT an authorization to replay on timeout.
    """
    if not isinstance(status, dict) or status.get('ok') is not True:
        return None
    if not isinstance(playback_target_reply, dict) or playback_target_reply.get('ok') is not True:
        return None
    state = status.get('state')
    selection = playback_target_reply.get('target_selection')
    if not isinstance(state, dict) or not isinstance(selection, dict):
        return None
    player, sonos, stream = (state.get('player'), state.get('sonos'),
                             state.get('stream'))
    if not all(isinstance(part, dict) for part in (player, sonos, stream)):
        return None
    if state.get('schema_version') != 1:
        return None
    # A pending group cleanup no longer blocks here: the player releases an
    # idle group of its own speakers before PLAY, or refuses with a reason.
    pending = sonos.get('group_cleanup_pending')
    if type(pending) is not bool:
        return None

    mode = player.get('mode')
    owned = sonos.get('owned')
    active = stream.get('active')
    if type(owned) is not bool or type(active) is not bool:
        return None
    if pending and not (mode in ('STOPPED', 'ERROR') and not owned and not active):
        return None

    if mode == 'STOPPED':
        # Selection is only intent, not ownership. An explicit user press
        # may start it, but only when a fresh player ACK exists.
        if owned is False and active is False and selection.get('selected') is True:
            return 'play-selected'
    elif mode == 'PLAYING':
        if owned is True and active is True:
            return 'pause'
    elif mode == 'PAUSED':
        if owned is True and active is True:
            return 'resume'
    elif mode == 'ERROR':
        # A released error (nothing of ours left on Sonos): PLAY tries again.
        # The player clears the error only if its session is fully released.
        if owned is False and active is False and selection.get('selected') is True:
            return 'play-selected'
    return None


def plan_stop(status, playback_target_reply):
    """Authorize STOP only for an acknowledged, owned active playback.

    While STOPPED (nothing of ours on Sonos) STOP is allowed too: the player
    then only selects the first track again. In ERROR, or with a leftover
    group, STOP asks the player to recover ('reset').

    A selected target alone never authorizes STOP. The player performs its
    independent live URI, topology, transport, and ownership checks.
    """
    if not isinstance(status, dict) or status.get('ok') is not True:
        return None
    if not isinstance(playback_target_reply, dict) or playback_target_reply.get('ok') is not True:
        return None
    state = status.get('state')
    selection = playback_target_reply.get('target_selection')
    if not isinstance(state, dict) or not isinstance(selection, dict):
        return None
    if state.get('schema_version') != 1:
        return None
    player = state.get('player')
    sonos = state.get('sonos')
    stream = state.get('stream')
    if not all(isinstance(part, dict) for part in (player, sonos, stream)):
        return None
    if player.get('mode') == 'ERROR':
        # STOP acknowledges any error: the player cleans up and starts over
        # (own stream only with URI proof, unproven groups only forgotten).
        return 'reset'
    if sonos.get('group_cleanup_pending') is not False:
        # A group left over without error: STOP lets the player clean up too.
        return 'reset' if player.get('mode') in ('STOPPED', 'NO_DISC') else None
    if player.get('mode') == 'STOPPED':
        # Only moves the selection back to the first track; no Sonos write.
        if sonos.get('owned') is False and stream.get('active') is False:
            return 'stop'
        return None
    if selection.get('selected') is not True:
        return None
    if player.get('mode') not in ('PLAYING', 'PAUSED'):
        return None
    if sonos.get('owned') is not True or stream.get('active') is not True:
        return None
    return 'stop'



def plan_track_change(status, playback_target_reply, direction):
    """Plan a single NEXT/PREVIOUS event; never authorize foreign Sonos writes.

    In STOPPED this only changes the local track selection. While playing or
    paused, the controller independently revalidates live ownership, URI,
    transport and group topology before stopping/restarting its own stream.
    Unknown or contradictory snapshots fail closed.
    """
    if direction not in ('next', 'previous'):
        return None
    if not isinstance(status, dict) or status.get('ok') is not True:
        return None
    if not isinstance(playback_target_reply, dict) or playback_target_reply.get('ok') is not True:
        return None
    state = status.get('state')
    selection = playback_target_reply.get('target_selection')
    if not isinstance(state, dict) or not isinstance(selection, dict):
        return None
    if state.get('schema_version') != 1 or selection.get('selected') is not True:
        return None
    player = state.get('player')
    sonos = state.get('sonos')
    stream = state.get('stream')
    if not all(isinstance(x, dict) for x in (player, sonos, stream)):
        return None
    if sonos.get('group_cleanup_pending') is not False:
        return None
    owned = sonos.get('owned')
    active = stream.get('active')
    if type(owned) is not bool or type(active) is not bool:
        return None
    mode = player.get('mode')
    if mode == 'STOPPED' and owned is False and active is False:
        return direction
    if mode in ('PLAYING', 'PAUSED') and owned is True and active is True:
        return direction
    return None


# Disc states in which EJECT may open the tray: a readable audio CD, and a
# disc that cannot be read or is still loading (a DVD or data CD put in by
# mistake must come out with the player's own button too).
EJECTABLE_DISC_MODES = frozenset(('READY', 'UNREADABLE', 'LOADING'))
# Player modes that go with them: an unreadable or loading disc leaves the
# player in NO_DISC, since there are no tracks to play.
EJECT_PLAYER_MODES = {'READY': ('STOPPED', 'ERROR'),
                      'UNREADABLE': ('STOPPED', 'ERROR', 'NO_DISC'),
                      'LOADING': ('STOPPED', 'ERROR', 'NO_DISC')}


def plan_eject(status):
    """Permit candidate EJECT only for a locally idle player with a disc inside.

    The disc may be a readable audio CD or one that cannot be read or is
    still loading. The player independently revalidates drive identity,
    lock, reader, media state and the physical eject boundary. No Sonos
    target is needed.
    """
    if not isinstance(status, dict) or status.get('ok') is not True:
        return None
    state = status.get('state')
    if not isinstance(state, dict) or state.get('schema_version') != 1:
        return None
    player, sonos, stream, disc = (
        state.get('player'), state.get('sonos'), state.get('stream'), state.get('disc'))
    if not all(isinstance(x, dict) for x in (player, sonos, stream, disc)):
        return None
    disc_mode = disc.get('mode')
    if (disc_mode not in EJECTABLE_DISC_MODES
            or player.get('mode') not in EJECT_PLAYER_MODES[disc_mode]
            or sonos.get('owned') is not False
            or type(sonos.get('group_cleanup_pending')) is not bool
            or stream.get('active') is not False):
        return None
    return 'eject'
