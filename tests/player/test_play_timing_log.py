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


class StartBufferHandOverTests(unittest.TestCase):
    def controller(self):
        speaker = FakePlayer()
        server = FakeServer()
        controller = Controller(PlayerState().disc_loaded((1, 2, 3)), speaker.uid, '192.0.2.10',
                                8765, server, verify=lambda uid: speaker)
        return controller, server

    def test_buffer_of_the_selected_track_goes_to_the_server(self):
        controller, server = self.controller()
        asked = []
        controller.start_buffer_for = lambda track: asked.append(track) or '/run/x/start.pcm'
        with redirect_stdout(io.StringIO()):
            controller.play()
        self.assertEqual(asked, [controller.state.selected_track])
        self.assertEqual(server.options['start_pcm'], '/run/x/start.pcm')

    def test_no_buffer_or_a_failing_one_starts_as_before(self):
        def broken(_track):
            raise OSError('gone')
        for hook in (None, lambda track: None, broken):
            with self.subTest(hook=hook):
                controller, server = self.controller()
                controller.start_buffer_for = hook
                with redirect_stdout(io.StringIO()):
                    controller.play()
                self.assertNotIn('start_pcm', server.options)
                self.assertTrue(server.up)
