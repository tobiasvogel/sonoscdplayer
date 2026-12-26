"""Metadata and library requests of the control socket, one function each.

serve() looks the command up in METADATA_REQUEST_HANDLERS and calls the
handler on its single worker. The handlers only validate and queue: SQLite,
cover files and network lookups run in the metadata worker's own executor.
Each returns the reply dict; serve() publishes the status afterwards.
"""
from sonoscdplayer.player.state import Mode

METADATA_UNAVAILABLE = 'metadata unavailable'


def _response(controller, *, ok, error=None):
    # Imported late: service imports this module.
    from sonoscdplayer.player.service import response
    return response(controller, ok=ok, error=error)


def _queued(controller):
    reply = _response(controller, ok=True)
    reply['queued'] = True
    return reply


def edit_metadata(controller, request, metadata_worker):
    """Manual correction of one field (album, artist or a track's title/artist)."""
    if set(request) - {'command', 'token', 'field', 'track', 'value'} or not all(
            field_name in request for field_name in ('token', 'field', 'value')):
        return _response(controller, ok=False, error='invalid metadata edit keys')
    if metadata_worker is None:
        return _response(controller, ok=False, error=METADATA_UNAVAILABLE)
    try:
        metadata_worker.enqueue_edit(disc_token=request['token'], field=request['field'],
                                     track=request.get('track'), value=request['value'])
    except (ValueError, RuntimeError) as exc:
        return _response(controller, ok=False, error=str(exc))
    return _queued(controller)


def release_request(controller, request, metadata_worker):
    """lookup-releases, select-release and release-detail."""
    if metadata_worker is None:
        return _response(controller, ok=False, error=METADATA_UNAVAILABLE)
    name = request['command']
    try:
        if name == 'lookup-releases' and set(request) == {'command', 'token'}:
            metadata_worker.enqueue_release_search(disc_token=request['token'])
            return _queued(controller)
        if name == 'select-release' and set(request) == {
                'command', 'token', 'release_id', 'keep_manual'}:
            metadata_worker.enqueue_release_selection(
                disc_token=request['token'], release_id=request['release_id'],
                keep_manual=request['keep_manual'])
            return _queued(controller)
        if name == 'release-detail' and set(request) == {'command', 'token', 'release_id'}:
            detail = metadata_worker.release_detail_for(
                disc_token=request['token'], release_id=request['release_id'])
            reply = _response(controller, ok=True)
            reply['release_detail'] = detail
            return reply
        return _response(controller, ok=False, error='invalid release request')
    except (ValueError, RuntimeError) as exc:
        return _response(controller, ok=False, error=str(exc))


def cover_request(controller, request, metadata_worker):
    """upload-cover and remove-cover; image processing stays in the metadata worker."""
    if metadata_worker is None:
        return _response(controller, ok=False, error=METADATA_UNAVAILABLE)
    try:
        if request['command'] == 'upload-cover' and set(request) == {
                'command', 'token', 'upload_id'}:
            metadata_worker.enqueue_cover(disc_token=request['token'],
                                          upload_id=request['upload_id'])
            return _queued(controller)
        if request['command'] == 'remove-cover' and set(request) == {'command', 'token'}:
            metadata_worker.enqueue_cover(disc_token=request['token'], remove=True)
            return _queued(controller)
        return _response(controller, ok=False, error='invalid cover request')
    except (ValueError, RuntimeError) as exc:
        return _response(controller, ok=False, error=str(exc))


def _playback_idle_for_library_changes(controller):
    mode = getattr(getattr(controller, 'state', None), 'mode', None)
    return not (mode != Mode.STOPPED or getattr(controller, 'owned_url', None)
                or getattr(controller, '_joined', False)
                or getattr(controller, '_group_uncertain', False))


def library_maintenance(controller, request, metadata_worker):
    """Statistics, bulk delete, clear all, prune unused covers."""
    if metadata_worker is None:
        return _response(controller, ok=False, error=METADATA_UNAVAILABLE)
    try:
        from sonoscdplayer.metadata.library_maintenance import validate_maintenance
        required = {'command', 'action'}
        if set(request) not in (required, required | {'tokens'}, required | {'confirmation'}):
            raise ValueError('invalid maintenance request')
        action, disc_tokens, confirmation = validate_maintenance(
            request['action'], request.get('tokens'), request.get('confirmation'))
        if action != 'stats' and not _playback_idle_for_library_changes(controller):
            raise ValueError('stop playback and finish group cleanup first')
        metadata_worker.enqueue_library_maintenance(
            action=action,
            disc_tokens=list(disc_tokens) if action == 'bulk-delete' else None,
            confirmation=confirmation)
    except (ValueError, RuntimeError, TypeError, KeyError) as exc:
        return _response(controller, ok=False, error=str(exc))
    return _queued(controller)


def library_import(controller, request, metadata_worker):
    """Import an archive the web service has staged."""
    if metadata_worker is None:
        return _response(controller, ok=False, error=METADATA_UNAVAILABLE)
    try:
        if set(request) != {'command', 'upload_id'}:
            raise ValueError('invalid import request')
        import_sequence = metadata_worker.enqueue_library_import(request['upload_id'])
    except (ValueError, RuntimeError, TypeError, KeyError) as exc:
        return _response(controller, ok=False, error=str(exc))
    reply = _queued(controller)
    reply['import_seq'] = import_sequence
    return reply


def library_manage(controller, request, metadata_worker):
    """Edit or delete one library entry."""
    if metadata_worker is None:
        return _response(controller, ok=False, error=METADATA_UNAVAILABLE)
    try:
        from sonoscdplayer.metadata.library_manage import validate_manage
        required = {'command', 'token', 'action'}
        if set(request) not in (required, required | {'changes'}):
            raise ValueError('invalid library manage fields')
        disc_token, action, changes = validate_manage(
            request['token'], request['action'], request.get('changes'))
        metadata_worker.enqueue_library_manage(
            disc_token=disc_token, action=action,
            changes=([{'field': field,
                       **({'track': track_number} if track_number else {}),
                       'value': value}
                      for field, track_number, value in changes]
                     if action == 'edit' else None))
    except (ValueError, RuntimeError, TypeError, KeyError) as exc:
        return _response(controller, ok=False, error=str(exc))
    return _queued(controller)


def library_lookup(controller, request, metadata_worker):
    """library-query (search a page) and library-detail (one entry)."""
    if metadata_worker is None:
        return _response(controller, ok=False, error=METADATA_UNAVAILABLE)
    try:
        if request['command'] == 'library-query' and set(request) == {
                'command', 'query', 'offset', 'limit'}:
            metadata_worker.enqueue_library(query=request['query'],
                                            offset=request['offset'], limit=request['limit'])
        elif request['command'] == 'library-detail' and set(request) == {'command', 'token'}:
            metadata_worker.enqueue_library(disc_token=request['token'])
        else:
            raise ValueError('invalid library request')
    except (ValueError, RuntimeError) as exc:
        return _response(controller, ok=False, error=str(exc))
    return _queued(controller)


def reset_disc(controller, request, metadata_worker):
    """Forget the inserted CD's stored metadata and look it up again.

    No drive or Sonos access; playback is not touched.
    """
    if set(request) != {'command'}:
        return _response(controller, ok=False, error='invalid request keys')
    if metadata_worker is None:
        return _response(controller, ok=False, error=METADATA_UNAVAILABLE)
    try:
        metadata_worker.reset_current()
    except Exception as exc:
        return _response(controller, ok=False, error=f'{type(exc).__name__}: {exc}')
    controller.metadata_snapshot = None
    print('[metadata] entry of the inserted CD reset; looking it up again', flush=True)
    return _response(controller, ok=True)


#: Command -> handler(controller, request, metadata_worker) -> reply.
METADATA_REQUEST_HANDLERS = {
    'edit-metadata': edit_metadata,
    'lookup-releases': release_request,
    'select-release': release_request,
    'release-detail': release_request,
    'upload-cover': cover_request,
    'remove-cover': cover_request,
    'library-maintenance': library_maintenance,
    'library-import': library_import,
    'library-manage': library_manage,
    'library-query': library_lookup,
    'library-detail': library_lookup,
    'reset-disc': reset_disc,
}
