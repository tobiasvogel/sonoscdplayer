"""Network aborts must release local playback without further queue I/O."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from requests.exceptions import ReadTimeout

from sonoscdplayer.player.controller import (
    Controller, SONOS_READ_GRACE_SECONDS, STARTUP_LIMIT_SECONDS,
)
from sonoscdplayer.player.state import Mode, PlayerState
from test_player_controller import FakeServer
from test_sonos_queue_transition_reads import QueuePlayer, _queued_controller


CLEANUP = 'sonoscdplayer.player.controller.remove_queue_block'
CLOCK = 'sonoscdplayer.player.controller.time.monotonic'


def _timeout(controller, speaker):
    with patch.object(speaker, 'get_current_transport_info',
                      side_effect=ReadTimeout('offline')):
        controller.refresh()


def _expire_grace(controller, speaker):
    with patch(CLOCK) as clock:
        clock.return_value = 100.0
        _timeout(controller, speaker)
        clock.return_value = 100.0 + SONOS_READ_GRACE_SECONDS
        _timeout(controller, speaker)


def _assert_local_abort(controller, speaker, server):
    assert controller.state.mode == Mode.ERROR
    assert controller.owned_url is None
    assert controller.player is None
    assert controller._queue_block is None
    assert not server.alive()
    assert speaker.stops == 0
    assert speaker.queue_plays == [0]
    assert speaker.plays == []
    assert server.starts == [1]


def test_w15c_expired_read_grace_skips_queue_cleanup(capsys):
    controller, speaker, server = _queued_controller()
    original_queue = speaker.queue.copy()
    capsys.readouterr()
    with patch(CLEANUP, return_value=0) as cleanup:
        _expire_grace(controller, speaker)
    _assert_local_abort(controller, speaker, server)
    cleanup.assert_not_called()
    assert speaker.queue == original_queue
    log = capsys.readouterr().out
    assert 'queue cleanup skipped' in log
    assert '0/3 removals confirmed' in log
    assert 'manual removal' in log


def test_w15c_startup_deadline_with_failed_read_skips_queue_cleanup():
    speaker, server = QueuePlayer(), FakeServer()
    controller = Controller(PlayerState().disc_loaded((1, 2, 3)),
                            speaker.uid, '192.0.2.10', 8765, server,
                            verify=lambda uid: speaker)
    with (patch(CLOCK) as clock,
          patch('sonoscdplayer.player.controller.queue_allowed', return_value=True),
          patch('sonoscdplayer.player.controller.track_didl',
                side_effect=lambda url, *args, **kwargs: url),
          patch('sonoscdplayer.player.controller.didl_item', side_effect=lambda item: item),
          patch(CLEANUP, return_value=0) as cleanup):
        clock.return_value = 100.0
        controller.play()
        assert controller.state.mode == Mode.STARTING
        assert controller._queue_block is not None
        clock.return_value = 100.0 + STARTUP_LIMIT_SECONDS
        _timeout(controller, speaker)
    _assert_local_abort(controller, speaker, server)
    cleanup.assert_not_called()
    assert len(speaker.queue) == 3


def test_w15c_network_abort_publishes_released_state_with_pending_group():
    controller, speaker, server = _queued_controller()
    member = SimpleNamespace(uid='TEST_MEMBER', unjoin=Mock())
    speaker.group.members.append(member)
    controller._joined = {member.uid: member}
    controller._group_coord = speaker
    controller._group_members = frozenset({member.uid})
    old_url = controller.owned_url
    snapshots = []
    controller.status_hook = lambda: snapshots.append(controller.status_snapshot())
    with patch(CLEANUP, return_value=0):
        _expire_grace(controller, speaker)
    _assert_local_abort(controller, speaker, server)
    assert controller._joined == {member.uid: member}
    assert controller._group_coord is speaker
    assert controller._group_uncertain
    assert controller._recovery_url == old_url
    member.unjoin.assert_not_called()
    assert snapshots, 'released ERROR must be published by the status hook'
    state = snapshots[-1]
    assert state['player']['mode'] == 'ERROR'
    assert state['stream']['active'] is False
    assert state['sonos']['owned'] is False
    assert state['sonos']['group_cleanup_pending'] is True


def test_w15c_recovered_read_grace_keeps_queue_session():
    controller, speaker, server = _queued_controller()
    block = controller._queue_block
    with patch(CLOCK) as clock, patch(CLEANUP) as cleanup:
        clock.return_value = 100.0
        _timeout(controller, speaker)
        clock.return_value = 100.0 + SONOS_READ_GRACE_SECONDS - 0.1
        _timeout(controller, speaker)
        assert controller.state.mode == Mode.PLAYING
        assert server.alive()
        controller.refresh()
    assert controller.state.mode == Mode.PLAYING
    assert controller._sonos_read_failure_since is None
    assert controller._queue_block is block
    cleanup.assert_not_called()
    assert speaker.stops == 0


def test_w15c_normal_stop_still_cleans_queue():
    controller, speaker, server = _queued_controller()
    block = controller._queue_block
    with patch(CLEANUP, return_value=3) as cleanup:
        controller.stop()
    cleanup.assert_called_once_with(speaker, block)
    assert controller.state.mode == Mode.STOPPED
    assert controller._queue_block is None
    assert not server.alive()
    assert speaker.stops == 1


def test_w15c_foreign_uri_error_still_attempts_normal_queue_cleanup():
    controller, speaker, server = _queued_controller()
    block = controller._queue_block
    speaker.uri = 'http://foreign.example/track.wav'
    with patch(CLEANUP, return_value=3) as cleanup:
        controller.refresh()
    _assert_local_abort(controller, speaker, server)
    cleanup.assert_called_once_with(speaker, block)


def test_w15c_new_play_never_retries_abandoned_queue_block():
    controller, speaker, server = _queued_controller()
    with patch(CLEANUP, return_value=0) as cleanup:
        _expire_grace(controller, speaker)
        _assert_local_abort(controller, speaker, server)
        # Model a user who has stopped the old transport in the Sonos app.
        speaker.transport = 'STOPPED'
        controller.reset()
        controller.use_queue = False
        controller.play(speaker.uid)
        speaker.transport = 'PLAYING'
        controller.refresh()
        assert controller.state.mode == Mode.PLAYING
        assert controller._queue_block is None
        controller.stop()
    cleanup.assert_not_called()
    assert server.starts == [1, 1]
    assert speaker.stops == 1
    assert len(speaker.queue) == 3
