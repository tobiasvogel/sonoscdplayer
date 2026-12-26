"""Offline regression coverage for recovery of a released, failed session."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from requests.exceptions import ConnectTimeout

from sonoscdplayer.drive.disc_monitor import DiscMonitor
from sonoscdplayer.drive.disc_startup import CDS_DISC_OK, CDS_NO_DISC
from sonoscdplayer.drive.disc_state import DiscStatus
from sonoscdplayer.player.controller import Controller
from sonoscdplayer.player.service import disc_allows_new_play, handle_command
from sonoscdplayer.player.state import Mode, PlayerState
from disc_monitor_fakes import fake_lock
from test_player_groups import Server, Topology, URL, FOREIGN_URL


@pytest.fixture
def residual_group():
    topology = Topology()
    a, b, c = (topology.devices[uid] for uid in ('A', 'B', 'C'))
    server = Server()

    def verify(uid):
        speaker = topology.devices[uid]
        if len(speaker.group.members) != 1 or speaker.transport != 'STOPPED':
            raise RuntimeError('not stopped solo')
        return speaker

    controller = Controller(PlayerState().disc_loaded((1, 2)).failed('network lost'),
                            'A', '192.0.2.10', 8765, server, verify=verify,
                            find_many=lambda uids: {uid: topology.devices[uid] for uid in uids})
    controller.use_queue = False
    controller._joined = {'B': b, 'C': c}
    controller._group_coord = a
    controller._group_members = frozenset(('B', 'C'))
    controller._group_uncertain = True
    controller._recovery_url = URL
    controller.disc_status = DiscStatus.ready('/dev/sr0', 2)
    topology.leaders.update(B='A', C='A')
    a.uri = FOREIGN_URL
    a.transport = 'STOPPED'
    return controller, topology, a, b, c


def selected_play(controller):
    selection = NS(coordinator_uid=lambda: 'A', member_uids=lambda: ['B', 'C'])
    return handle_command(controller, {'command': 'play-selected'}, selection)


def assert_no_start(controller, a, b, c):
    assert not controller.server.alive()
    assert controller.owned_url is None
    assert a.play_calls == 0
    assert a.stop_calls == b.stop_calls == c.stop_calls == 0


def monitor_for(controller, media=CDS_DISC_OK):
    identity = object()
    toc = NS(tracks=[NS(number=1), NS(number=2)])
    monitor = DiscMonitor('/dev/sr0', identity, media=lambda _: media,
                          toc=lambda _: toc, path_exists=lambda _: True,
                          read_disc_identity=lambda _: identity, lock=fake_lock)
    monitor.loaded_toc = toc
    return monitor


@pytest.mark.parametrize('mode', [Mode.ERROR, Mode.STOPPED])
def test_new_play_after_stopped_residual_group(residual_group, mode):
    controller, topology, a, b, c = residual_group
    if mode == Mode.STOPPED:
        controller.state = controller.state.reset_error()
    # The service performs this physical guard before dispatching PLAY.
    assert disc_allows_new_play(controller, {'command': 'play-selected'},
                               monitor_for(controller))
    reply = selected_play(controller)
    assert reply['ok'], reply
    assert controller.state.mode == Mode.STARTING
    assert controller.server.alive()
    assert a.play_calls == 1
    assert a.stop_calls == 0
    assert b.unjoin_calls == c.unjoin_calls == 1
    assert not controller._group_uncertain
    assert topology.leaders == {'A': 'A', 'B': 'A', 'C': 'A'}


@pytest.mark.parametrize('transport', ['PLAYING', 'PAUSED_PLAYBACK', 'TRANSITIONING'])
def test_foreign_active_or_paused_residual_group_stays_pending(residual_group, transport):
    controller, topology, a, b, c = residual_group
    a.transport = transport
    reply = selected_play(controller)
    assert not reply['ok']
    assert 'group cleanup uncertain' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == c.unjoin_calls == 0
    assert controller._group_uncertain
    assert set(controller._joined) == {'B', 'C'}
    assert a.uri == FOREIGN_URL


def test_unexpected_coordinator_is_not_touched(residual_group):
    controller, topology, a, b, c = residual_group
    topology.leaders.update(A='C', B='C', C='C')
    reply = selected_play(controller)
    assert not reply['ok']
    assert 'group cleanup uncertain' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == c.unjoin_calls == 0
    assert set(controller._joined) == {'B', 'C'}


def test_new_foreign_member_blocks_recovery(residual_group):
    controller, topology, a, b, c = residual_group
    controller._joined.pop('C')  # C is no longer a tracked member
    controller._group_members = frozenset(('B',))
    reply = selected_play(controller)
    assert not reply['ok']
    assert 'group cleanup uncertain' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == c.unjoin_calls == 0
    assert set(controller._joined) == {'B'}


def test_transport_change_aborts_remaining_unjoins(residual_group):
    controller, topology, a, b, c = residual_group
    original = b.unjoin

    def unjoin_then_foreign_playback():
        original()
        a.transport = 'PLAYING'

    b.unjoin = unjoin_then_foreign_playback
    reply = selected_play(controller)
    assert not reply['ok']
    assert 'group cleanup uncertain' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == 1
    assert c.unjoin_calls == 0
    assert set(controller._joined) == {'C'}
    assert controller._group_uncertain
    assert topology.leaders['C'] == 'A'


def test_rejoined_member_aborts_remaining_unjoins(residual_group):
    controller, topology, a, b, c = residual_group
    original_group = type(c).group
    reads = [0]

    # Rejoin B after its own standalone confirmation, on C's next check.
    def get_group(speaker):
        if speaker is c and b.unjoin_calls:
            reads[0] += 1
            topology.leaders['B'] = 'A'
        return original_group.fget(speaker)

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(type(c), 'group', property(get_group))
        reply = selected_play(controller)
    assert not reply['ok']
    assert 'group cleanup uncertain' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == 1 and c.unjoin_calls == 0
    assert reads[0] >= 1
    assert set(controller._joined) == {'C'}


def test_direct_playpause_after_error_is_explicit_new_play(residual_group):
    controller, topology, a, b, c = residual_group
    request = {'command': 'playpause', 'uid': 'A'}
    assert disc_allows_new_play(controller, request, monitor_for(controller))
    reply = handle_command(controller, request)
    assert reply['ok'], reply
    assert a.play_calls == 1 and a.stop_calls == 0
    assert b.unjoin_calls == c.unjoin_calls == 1
    assert topology.leaders == {'A': 'A', 'B': 'B', 'C': 'C'}


def test_transport_change_before_first_unjoin(residual_group):
    controller, topology, a, b, c = residual_group
    a.get_current_transport_info = Mock(side_effect=[
        {'current_transport_state': 'STOPPED'},
        {'current_transport_state': 'PAUSED_PLAYBACK'},
    ])
    reply = selected_play(controller)
    assert not reply['ok']
    assert 'group cleanup uncertain' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == c.unjoin_calls == 0
    assert set(controller._joined) == {'B', 'C'}


def test_timeout_before_unjoin_retains_group(residual_group):
    controller, topology, a, b, c = residual_group
    a.get_current_transport_info = Mock(side_effect=ConnectTimeout('offline'))
    reply = selected_play(controller)
    assert not reply['ok']
    assert 'group cleanup uncertain' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == c.unjoin_calls == 0
    assert set(controller._joined) == {'B', 'C'}


def test_already_detached_members_allow_new_play_without_unjoin(residual_group):
    controller, topology, a, b, c = residual_group
    topology.leaders.update(B='B', C='C')
    reply = selected_play(controller)
    assert reply['ok'], reply
    assert b.unjoin_calls == c.unjoin_calls == 0
    assert a.play_calls == 1
    assert not controller._group_uncertain


def test_missing_medium_is_rejected_before_any_sonos_contact(residual_group):
    controller, topology, a, b, c = residual_group
    a.get_current_transport_info = Mock(side_effect=AssertionError('Sonos I/O'))
    a.get_current_track_info = Mock(side_effect=AssertionError('Sonos I/O'))
    assert not disc_allows_new_play(controller, {'command': 'play-selected'},
                                   monitor_for(controller, CDS_NO_DISC))
    assert_no_start(controller, a, b, c)
    a.get_current_transport_info.assert_not_called()
    a.get_current_track_info.assert_not_called()
    assert b.unjoin_calls == c.unjoin_calls == 0


def test_local_reader_blocks_recovery_even_on_direct_controller_call(residual_group):
    controller, topology, a, b, c = residual_group
    controller.server.is_disc_audio_reader_active = lambda: True
    reply = selected_play(controller)
    assert not reply['ok']
    assert 'group cleanup uncertain' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == c.unjoin_calls == 0


def test_no_disc_can_confirm_manual_detach_without_sonos_write(residual_group):
    controller, topology, a, b, c = residual_group
    controller.state = controller.state.disc_removed()
    topology.leaders.update(B='B', C='C')
    reply = handle_command(controller, {'command': 'resolve-group-recovery', 'confirm': True})
    assert reply['ok'], reply
    assert reply['group_recovery']['state'] == 'clear'
    assert not controller._group_uncertain
    assert controller.state.mode == Mode.NO_DISC
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == c.unjoin_calls == 0


def test_explicit_uri_recovery_still_refuses_changed_uri_without_disc(residual_group):
    controller, topology, a, b, c = residual_group
    controller.state = controller.state.disc_removed()
    reply = handle_command(controller, {'command': 'resolve-group-recovery', 'confirm': True})
    assert not reply['ok']
    assert 'ownership changed' in reply['error']
    assert_no_start(controller, a, b, c)
    assert b.unjoin_calls == c.unjoin_calls == 0
    assert set(controller._joined) == {'B', 'C'}
