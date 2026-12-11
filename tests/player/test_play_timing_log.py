"""[play-timing]: one line per start, for the start-buffer measurements."""
from contextlib import redirect_stdout
import io
import unittest
from unittest.mock import patch

from sonoscdplayer.player.controller import Controller
from sonoscdplayer.player.state import PlayerState

from test_player_controller import FakePlayer, FakeServer


class PlayTimingLogTests(unittest.TestCase):
    def controller(self):
        speaker = FakePlayer()
        return Controller(PlayerState().disc_loaded((1, 2, 3)), speaker.uid, '192.0.2.10',
                          8765, FakeServer(), verify=lambda uid: speaker)

    def test_one_line_then_nothing(self):
        controller = self.controller()
        controller._play_timing = (2, 100.0, 101.25, 101.5)
        out = io.StringIO()
        with redirect_stdout(out), patch('sonoscdplayer.player.controller.time.monotonic',
                                         return_value=104.0):
            controller._log_play_timing()
            controller._log_play_timing()
        self.assertEqual(out.getvalue(), '[play-timing] track=2 pcm_ready=1.25 '
                                         'sonos_play_sent=1.50 playing=4.00\n')

    def test_play_records_the_timeline(self):
        controller = self.controller()
        with redirect_stdout(io.StringIO()):
            controller.play()
        track, entered, pcm_ready, sent = controller._play_timing
        self.assertEqual(track, controller.state.selected_track)
        self.assertLessEqual(entered, pcm_ready)
        self.assertLessEqual(pcm_ready, sent)


if __name__ == '__main__':
    unittest.main()
