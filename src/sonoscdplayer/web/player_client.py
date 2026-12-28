"""Single-purpose JSON client for the existing private player Unix socket."""
from __future__ import annotations

import json
from pathlib import Path

from sonoscdplayer.system.player_socket import PlayerReplyError, request_player


MAX_REPLY = 65536
# Up to 99 titles and artists of 160 UTF-8 characters each, plus a page
# of library entries or release candidates. Keep short control replies small.
MAX_METADATA_REPLY = 256 * 1024


class PlayerUnavailable(RuntimeError):
    """The player did not return a complete response; operation may be unknown."""


class PlayerClient:
    """Send one bounded request; never retry side-effecting commands."""

    def __init__(self, path: str | Path):
        self.path = str(path)

    def request(self, payload: dict, *, timeout: float = 35) -> dict:
        """Exchange one newline-delimited JSON object with the player."""
        if not isinstance(payload, dict):
            raise ValueError('invalid player payload')
        request_bytes = json.dumps(payload, ensure_ascii=False,
                                   separators=(',', ':')).encode('utf-8')
        if len(request_bytes) + 1 > 4096:
            raise ValueError('player request too large')
        full_disc = payload.get('command') in ('dashboard', 'library', 'release-detail')
        try:
            return request_player(payload, timeout_seconds=timeout, socket_path=self.path,
                                  connect_timeout_seconds=3,
                                  max_reply_bytes=MAX_METADATA_REPLY if full_disc else MAX_REPLY)
        except PlayerReplyError as exc:
            raise PlayerUnavailable('incomplete or invalid player reply; outcome unknown') from exc
        except OSError as exc:
            raise PlayerUnavailable('player unavailable or response unknown') from exc


# Expose ONLY deliberate, already-supported controls, never raw arbitrary RPC.
SIMPLE_COMMANDS = frozenset({
    'play-selected', 'pause', 'resume', 'stop', 'next', 'previous',
    'eject', 'reset-disc', 'volume +1', 'volume -1',
})


def command_payload(request_body: dict) -> dict:
    """Validate the web API subset of the player's command protocol."""
    if not isinstance(request_body, dict) or set(request_body) - {'command', 'uid', 'members'}:
        raise ValueError('invalid command fields')
    command = request_body.get('command')
    if not isinstance(command, str):
        raise ValueError('invalid command')
    if command in SIMPLE_COMMANDS:
        if set(request_body) != {'command'}:
            raise ValueError('unexpected command fields')
        return {'command': command}
    if command == 'set-target':
        uid = request_body.get('uid')
        members = request_body.get('members', [])
        import re
        valid_uid = lambda candidate_uid: isinstance(candidate_uid, str) and 1 <= len(candidate_uid) <= 128 and bool(re.fullmatch(r'[A-Za-z0-9_:-]+', candidate_uid))
        if not valid_uid(uid) or not isinstance(members, list) or len(members) > 32 or any(not valid_uid(candidate_uid) for candidate_uid in members):
            raise ValueError('invalid target')
        if set(request_body) - {'command', 'uid', 'members'}:
            raise ValueError('invalid target fields')
        return {'command': command, 'uid': uid, 'members': members}
    raise ValueError('unsupported command')


def cover_payload(request_body: dict, operation: str) -> dict:
    """Allow only the exact disc token and an opaque staging identifier."""
    from sonoscdplayer.metadata.manual_cover import valid_upload_id
    if type(request_body) is not dict:
        raise ValueError('invalid cover request')
    disc_token = request_body.get('token')
    if type(disc_token) is not str or not valid_upload_id(disc_token):
        raise ValueError('invalid disc token')
    if operation == 'upload' and set(request_body) == {'token', 'upload_id'} and valid_upload_id(request_body['upload_id']):
        return {'command': 'upload-cover', 'token': disc_token, 'upload_id': request_body['upload_id']}
    if operation == 'remove' and set(request_body) == {'token'}:
        return {'command': 'remove-cover', 'token': disc_token}
    raise ValueError('invalid cover request')


def metadata_edit_payload(request_body: dict) -> dict:
    """Bounded, single-field edit forwarded to the player with disc identity proof."""
    from sonoscdplayer.metadata.manual_edits import validate_edit
    if (not isinstance(request_body, dict)
            or set(request_body) - {'token', 'field', 'track', 'value'}):
        raise ValueError('invalid metadata edit fields')
    disc_token = request_body.get('token')
    if not isinstance(disc_token, str) or len(disc_token) != 32 or any(character not in '0123456789abcdef' for character in disc_token):
        raise ValueError('invalid disc token')
    if 'value' not in request_body or 'field' not in request_body:
        raise ValueError('missing metadata value or field')
    field, track, value = validate_edit(request_body['field'], request_body.get('track'),
                                        request_body['value'])
    result = {'command': 'edit-metadata', 'token': disc_token, 'field': field, 'value': value}
    if track is not None:
        result['track'] = track
    return result


def release_payload(request_body: dict, operation: str) -> dict:
    """Validate a release request (search, detail, select) from the web API.

    The disc token is qualified by disc and table of contents; release IDs are
    canonical MusicBrainz UUIDs.

    Raises:
        ValueError: invalid token, fields or operation.
    """
    from sonoscdplayer.metadata.release_selection import valid_release_id
    if type(request_body) is not dict:
        raise ValueError('invalid release request')
    disc_token = request_body.get('token')
    if (type(disc_token) is not str or len(disc_token) != 32 or
            any(character not in '0123456789abcdef' for character in disc_token)):
        raise ValueError('invalid disc token')
    if operation == 'search' and set(request_body) == {'token'}:
        return {'command': 'lookup-releases', 'token': disc_token}
    if operation in ('detail', 'select'):
        expected = {'token', 'release_id', 'keep_manual'} if operation == 'select' else {'token', 'release_id'}
        if set(request_body) != expected or not valid_release_id(request_body.get('release_id')):
            raise ValueError('invalid release fields')
        if operation == 'select':
            if type(request_body['keep_manual']) is not bool:
                raise ValueError('manual corrections decision required')
            return {'command': 'select-release', **request_body}
        return {'command': 'release-detail', **request_body}
    raise ValueError('invalid release operation')


def library_payload(request_body: dict, operation: str) -> dict:
    """Only bounded list/detail queries; no arbitrary SQL, paths or disc IDs."""
    from sonoscdplayer.metadata.library_index import validate_page, is_valid_disc_token
    if type(request_body) is not dict:
        raise ValueError('invalid library request')
    if operation == 'query' and set(request_body) == {'query', 'offset', 'limit'}:
        query, offset, limit = validate_page(request_body['query'], request_body['offset'],
                                             request_body['limit'])
        return {'command': 'library-query', 'query': query, 'offset': offset, 'limit': limit}
    if (operation == 'detail' and set(request_body) == {'token'}
            and is_valid_disc_token(request_body['token'])):
        return {'command': 'library-detail', 'token': request_body['token']}
    raise ValueError('invalid library request')




def library_maintenance_payload(request_body):
    """Whitelisted cache housekeeping; never accept paths or SQL from HTTP."""
    from sonoscdplayer.metadata.library_maintenance import validate_maintenance
    if type(request_body) is not dict or set(request_body) not in (
            {'action'}, {'action', 'tokens'}, {'action', 'confirmation'}):
        raise ValueError('invalid maintenance request')
    action, tokens, confirmation = validate_maintenance(
        request_body['action'], request_body.get('tokens'), request_body.get('confirmation'))
    result = {'command': 'library-maintenance', 'action': action}
    if action == 'bulk-delete':
        result['tokens'] = list(tokens)
    if confirmation is not None:
        result['confirmation'] = confirmation
    return result
def library_manage_payload(request_body: dict) -> dict:
    """Explicit, bounded edits only; never pass SQL keys or file paths."""
    from sonoscdplayer.metadata.library_manage import validate_manage
    if type(request_body) is not dict or set(request_body) not in ({'token', 'action'},
                                                    {'token', 'action', 'changes'}):
        raise ValueError('invalid library manage request')
    disc_token, action, changes = validate_manage(
        request_body['token'], request_body['action'], request_body.get('changes'))
    request = {'command': 'library-manage', 'token': disc_token, 'action': action}
    if action == 'edit':
        request['changes'] = [dict(field=field, value=value, **({'track': track} if track else {}))
                              for field, track, value in changes]
    return request
