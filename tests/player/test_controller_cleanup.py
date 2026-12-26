"""Small controller details from the code audit: start timing, refusal text, PLAY error path."""
from types import SimpleNamespace

import pytest

from sonoscdplayer.player.controller import Controller
from sonoscdplayer.player.state import Mode, PlayerState


class IdleServer:
    def __init__(self):
        self.closed = 0

    def alive(self):
        return False

    def is_disc_audio_reader_active(self):
        return False

    def start(self, track, **options):
        raise RuntimeError('stream server exited at startup')

    def close(self):
        self.closed += 1


def make_controller(verify=None):
    return Controller(PlayerState().disc_loaded((1, 2)), None, '192.0.2.10', 8765,
                      IdleServer(), verify)


def test_start_timing_exists_from_the_start_and_logs_nothing_without_a_start(capsys):
    controller = make_controller()
    assert controller._play_timing is None
    controller._log_play_timing()
    assert '[play-timing]' not in capsys.readouterr().out


def test_refusal_text_hides_speaker_ids_and_addresses():
    controller = make_controller()
    controller.note_rejection('play', 'RuntimeError: RINCON_ABC123 at 192.0.2.77 not found')
    assert controller.status_snapshot()['last_rejection']['reason'] == (
        'RuntimeError: <speaker> at <address> not found')


def test_group_cleanup_pending_follows_the_uncertain_flag():
    controller = make_controller()
    for joined in (None, ['member']):
        for uncertain in (False, True):
            controller._joined, controller._group_uncertain = joined, uncertain
            assert controller.status_snapshot()['sonos']['group_cleanup_pending'] is uncertain


def test_play_fails_cleanly_when_the_server_fails_before_a_player_exists():
    speaker = SimpleNamespace(uid='RINCON_TEST0000000001400', ip_address='192.0.2.20')
    controller = make_controller(lambda uid: speaker)
    controller._verify_releasing_leftover = lambda candidate, wanted: speaker
    controller._queue_block = {'first': 1, 'tracks': (1, 2), 'urls': []}   # left over
    with pytest.raises(RuntimeError, match='stream server exited'):
        controller.play(speaker.uid)
    assert controller.state.mode == Mode.ERROR
    assert controller.player is None
    assert controller.server.closed >= 1
