"""Metadata and library requests through the player's control socket.

Written before serve() was restructured: every branch is pinned here with
its replies and with what reaches the metadata worker.
"""
import json
import socket
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sonoscdplayer.player.service import serve
from sonoscdplayer.player.state import Mode

TOKEN = '0123456789abcdef0123456789abcdef'
RELEASE_ID = '12345678-1234-1234-1234-123456789abc'


class IdleServer:
    device = '/dev/sr0'

    def alive(self):
        return False

    def is_disc_audio_reader_active(self):
        return False


class StoppedController:
    """Just enough controller for serve(): stopped, nothing owned."""

    def __init__(self):
        self.state = SimpleNamespace(mode=Mode.STOPPED, error=None, selected_track=1,
                                     track_numbers=(1,))
        self.server = IdleServer()
        self.uid = None
        self.owned_url = None
        self._joined = None
        self._group_uncertain = False
        self.last_transport = 'STOPPED'
        self.status_hook = None
        self.metadata_snapshot = {'album': 'kept'}
        self.disc_status = None
        self.playback_target_revision = 0

    def status(self):
        return 'mode=STOPPED'

    def status_snapshot(self):
        return {'schema_version': 1,
                'player': {'mode': self.state.mode.value, 'track': 1, 'track_count': 1,
                           'error': None},
                'sonos': {'target_uid': None, 'transport': 'STOPPED', 'owned': False},
                'stream': {'active': False}}

    def refresh(self):
        pass

    def note_rejection(self, command, reason):
        pass


class RecordingMetadataWorker:
    """Records every call; ``fail_with`` makes the next enqueue raise."""

    destructive_maintenance_pending = False
    snapshot = None

    def __init__(self):
        self.calls = []
        self.fail_with = None

    def _record(self, name, **arguments):
        self.calls.append((name, arguments))
        if self.fail_with is not None:
            error, self.fail_with = self.fail_with, None
            raise error

    def observe(self, toc, text=None):
        return False

    def poll(self, toc):
        return False

    def enqueue_edit(self, **arguments):
        self._record('enqueue_edit', **arguments)

    def enqueue_release_search(self, **arguments):
        self._record('enqueue_release_search', **arguments)

    def enqueue_release_selection(self, **arguments):
        self._record('enqueue_release_selection', **arguments)

    def release_detail_for(self, **arguments):
        self._record('release_detail_for', **arguments)
        return {'tracks': ['One']}

    def enqueue_cover(self, **arguments):
        self._record('enqueue_cover', **arguments)

    def enqueue_library_maintenance(self, **arguments):
        self._record('enqueue_library_maintenance', **arguments)

    def enqueue_library_import(self, upload_id):
        self._record('enqueue_library_import', upload_id=upload_id)
        return 7

    def enqueue_library_manage(self, **arguments):
        self._record('enqueue_library_manage', **arguments)

    def enqueue_library(self, **arguments):
        self._record('enqueue_library', **arguments)

    def reset_current(self):
        self._record('reset_current')
        return True

    def library_snapshot(self):
        return {'ok': True, 'library': 'snapshot'}


def ask(path, payload, timeout=3.0):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(timeout)
        connection.connect(path)
        connection.sendall(json.dumps(payload).encode() + b'\n')
        reply = b''
        while not reply.endswith(b'\n'):
            block = connection.recv(4096)
            if not block:
                break
            reply += block
    return json.loads(reply)


@pytest.fixture
def service():
    """Start serve() with a stopped controller; yields (ask, worker, controller)."""
    started = []

    def start(metadata_worker):
        directory = tempfile.TemporaryDirectory()
        path = str(Path(directory.name) / 'control.sock')
        controller = StoppedController()
        stop = threading.Event()
        errors = []

        def run():
            try:
                serve(controller, path, poll_seconds=0.02, stop_event=stop,
                      metadata_worker=metadata_worker)
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while True:
            try:
                with socket.socket(socket.AF_UNIX) as probe:
                    probe.connect(path)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.01)
        started.append((directory, stop, thread, errors))
        return (lambda payload: ask(path, payload)), controller

    yield start
    for directory, stop, thread, errors in started:
        stop.set()
        thread.join(5)
        directory.cleanup()
        assert not errors, errors


# (request, expected call on the worker, extra reply fields)
ACCEPTED_REQUESTS = [
    ({'command': 'edit-metadata', 'token': TOKEN, 'field': 'album', 'value': 'A'},
     ('enqueue_edit', {'disc_token': TOKEN, 'field': 'album', 'track': None, 'value': 'A'}),
     {'queued': True}),
    ({'command': 'edit-metadata', 'token': TOKEN, 'field': 'track_title', 'track': 2,
      'value': 'B'},
     ('enqueue_edit', {'disc_token': TOKEN, 'field': 'track_title', 'track': 2, 'value': 'B'}),
     {'queued': True}),
    ({'command': 'lookup-releases', 'token': TOKEN},
     ('enqueue_release_search', {'disc_token': TOKEN}), {'queued': True}),
    ({'command': 'select-release', 'token': TOKEN, 'release_id': RELEASE_ID,
      'keep_manual': True},
     ('enqueue_release_selection', {'disc_token': TOKEN, 'release_id': RELEASE_ID,
                                    'keep_manual': True}), {'queued': True}),
    ({'command': 'release-detail', 'token': TOKEN, 'release_id': RELEASE_ID},
     ('release_detail_for', {'disc_token': TOKEN, 'release_id': RELEASE_ID}),
     {'release_detail': {'tracks': ['One']}}),
    ({'command': 'upload-cover', 'token': TOKEN, 'upload_id': 'u1'},
     ('enqueue_cover', {'disc_token': TOKEN, 'upload_id': 'u1'}), {'queued': True}),
    ({'command': 'remove-cover', 'token': TOKEN},
     ('enqueue_cover', {'disc_token': TOKEN, 'remove': True}), {'queued': True}),
    ({'command': 'library-maintenance', 'action': 'stats'},
     ('enqueue_library_maintenance', {'action': 'stats', 'disc_tokens': None,
                                      'confirmation': None}), {'queued': True}),
    ({'command': 'library-import', 'upload_id': 'i1'},
     ('enqueue_library_import', {'upload_id': 'i1'}), {'queued': True, 'import_seq': 7}),
    ({'command': 'library-manage', 'token': TOKEN, 'action': 'delete'},
     ('enqueue_library_manage', {'disc_token': TOKEN, 'action': 'delete', 'changes': None}),
     {'queued': True}),
    ({'command': 'library-query', 'query': 'abc', 'offset': 0, 'limit': 20},
     ('enqueue_library', {'query': 'abc', 'offset': 0, 'limit': 20}), {'queued': True}),
    ({'command': 'library-detail', 'token': TOKEN},
     ('enqueue_library', {'disc_token': TOKEN}), {'queued': True}),
    ({'command': 'reset-disc'}, ('reset_current', {}), {}),
]


@pytest.mark.parametrize('request_payload, expected_call, extra_fields', ACCEPTED_REQUESTS)
def test_accepted_requests_reach_the_worker(service, request_payload, expected_call,
                                            extra_fields):
    worker = RecordingMetadataWorker()
    ask_service, _ = service(worker)
    reply = ask_service(request_payload)
    assert reply['ok'] is True, reply
    for field, value in extra_fields.items():
        assert reply[field] == value
    assert worker.calls == [expected_call]


def test_library_manage_edit_changes_are_passed_as_field_dicts(service):
    worker = RecordingMetadataWorker()
    ask_service, _ = service(worker)
    reply = ask_service({'command': 'library-manage', 'token': TOKEN, 'action': 'edit',
                         'changes': [{'field': 'album', 'value': 'New'},
                                     {'field': 'track_title', 'track': 3, 'value': 'T'}]})
    assert reply['ok'] is True, reply
    name, arguments = worker.calls[0]
    assert name == 'enqueue_library_manage' and arguments['action'] == 'edit'
    assert arguments['changes'] == [{'field': 'album', 'value': 'New'},
                                    {'field': 'track_title', 'track': 3, 'value': 'T'}]


def test_reset_disc_clears_the_published_metadata(service):
    ask_service, controller = service(RecordingMetadataWorker())
    assert ask_service({'command': 'reset-disc'})['ok'] is True
    assert controller.metadata_snapshot is None


@pytest.mark.parametrize('request_payload, error', [
    ({'command': 'edit-metadata', 'token': TOKEN, 'field': 'album'}, 'invalid metadata edit keys'),
    ({'command': 'edit-metadata', 'token': TOKEN, 'field': 'album', 'value': 'A', 'x': 1},
     'invalid metadata edit keys'),
    ({'command': 'lookup-releases', 'token': TOKEN, 'x': 1}, 'invalid release request'),
    ({'command': 'select-release', 'token': TOKEN, 'release_id': RELEASE_ID},
     'invalid release request'),
    ({'command': 'release-detail', 'token': TOKEN}, 'invalid release request'),
    ({'command': 'upload-cover', 'token': TOKEN}, 'invalid cover request'),
    ({'command': 'remove-cover', 'token': TOKEN, 'upload_id': 'u'}, 'invalid cover request'),
    ({'command': 'library-maintenance', 'action': 'stats', 'x': 1},
     'invalid maintenance request'),
    ({'command': 'library-import'}, 'invalid import request'),
    ({'command': 'library-manage', 'token': TOKEN}, 'invalid library manage fields'),
    ({'command': 'library-query', 'query': 'abc'}, 'invalid library request'),
    ({'command': 'library-detail', 'token': TOKEN, 'x': 1}, 'invalid library request'),
    ({'command': 'reset-disc', 'uid': 'X'}, 'invalid request keys'),
])
def test_malformed_requests_are_refused_without_worker_calls(service, request_payload, error):
    worker = RecordingMetadataWorker()
    ask_service, _ = service(worker)
    reply = ask_service(request_payload)
    assert reply['ok'] is False
    assert reply['error'] == error
    assert worker.calls == []


@pytest.mark.parametrize('request_payload', [payload for payload, _, _ in ACCEPTED_REQUESTS])
def test_without_metadata_every_request_is_refused(service, request_payload):
    ask_service, _ = service(None)
    reply = ask_service(request_payload)
    assert reply['ok'] is False
    assert reply['error'] == 'metadata unavailable'


@pytest.mark.parametrize('request_payload', [
    payload for payload, call, _ in ACCEPTED_REQUESTS if call[0] != 'reset_current'])
def test_worker_errors_become_error_replies(service, request_payload):
    worker = RecordingMetadataWorker()
    worker.fail_with = RuntimeError('library write still pending')
    ask_service, _ = service(worker)
    reply = ask_service(request_payload)
    assert reply['ok'] is False
    assert reply['error'] == 'library write still pending'


def test_destructive_maintenance_needs_a_stopped_player_without_groups(service):
    worker = RecordingMetadataWorker()
    ask_service, controller = service(worker)
    controller.owned_url = 'http://player/stream'
    reply = ask_service({'command': 'library-maintenance', 'action': 'prune-auto',
                         'confirmation': 'DELETE UNUSED AUTO COVERS'})
    assert reply == {**reply, 'ok': False, 'error': 'stop playback and finish group cleanup first'}
    assert worker.calls == []


def test_library_snapshot_and_settings_status_are_answered_without_the_worker(service):
    ask_service, _ = service(RecordingMetadataWorker())
    assert ask_service({'command': 'library'}) == {'ok': True, 'library': 'snapshot'}
    assert ask_service({'command': 'settings-status'}) == {'ok': False, 'error': 'unavailable'}
    ask_without, _ = service(None)
    assert ask_without({'command': 'library'}) == {'ok': False,
                                                   'error': 'metadata unavailable'}
