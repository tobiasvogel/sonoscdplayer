"""The TOC checked before PLAY goes to the stream server, which does not read it again."""
from contextlib import redirect_stdout
import io
import unittest

from sonoscdplayer.audio.table_of_contents import (DiscTOC, TOCError, Track,
                                                   decode_toc_from_command_line,
                                                   encode_toc_for_command_line)

from sonoscdplayer.player.controller import Controller, TrackServerProcess
from sonoscdplayer.player.service import hand_checked_toc_to_next_play
from sonoscdplayer.player.state import Mode, PlayerState

from test_player_controller import FakePlayer, FakeServer

TOC = DiscTOC((Track(1, 0, 1000, 2, False), Track(2, 1000, 2500, 2, True)), 2500)


class TocCommandLineTests(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(decode_toc_from_command_line(encode_toc_for_command_line(TOC)), TOC)

    def test_broken_or_inconsistent_text_is_refused(self):
        good = encode_toc_for_command_line(TOC)
        for text in ('', 'nonsense', '{}', '{"leadout_lsn":1,"tracks":[]}',
                     good.replace('[2,1000', '[3,1000'), good.replace('[2,1000', '[2,1001')):
            with self.subTest(text=text), self.assertRaises(TOCError):
                decode_toc_from_command_line(text)


class ServerCommandTests(unittest.TestCase):
    def test_checked_toc_is_passed_to_the_server_process(self):
        started = []

        def popen(args, **_kwargs):
            started.append(args)
            raise OSError('not started in this test')
        server = TrackServerProcess('.', '/dev/sr0', 'player.toml', 8765, popen=popen)
        for toc in (TOC, None):
            with self.assertRaises(OSError):
                server.start(1, verified_toc=toc)
            server.server_process = None
        with_toc, without_toc = started
        self.assertEqual(with_toc[with_toc.index('--verified-toc') + 1],
                         encode_toc_for_command_line(TOC))
        self.assertNotIn('--verified-toc', without_toc)


class ControllerTests(unittest.TestCase):
    def controller(self):
        speaker = FakePlayer()
        server = FakeServer()
        return Controller(PlayerState().disc_loaded((1, 2)), speaker.uid, '192.0.2.10',
                          8765, server, verify=lambda uid: speaker), server

    def test_toc_checked_for_this_play_is_used_once(self):
        controller, server = self.controller()
        controller.toc_checked_for_next_play = TOC
        with redirect_stdout(io.StringIO()):
            controller.play()
        self.assertIs(server.options['verified_toc'], TOC)
        self.assertIsNone(controller.toc_checked_for_next_play)

    def test_without_a_checked_toc_the_server_reads_it_itself(self):
        controller, server = self.controller()
        with redirect_stdout(io.StringIO()):
            controller.play()
        self.assertNotIn('verified_toc', server.options)


class ServiceTests(unittest.TestCase):
    class Monitor:
        loaded_toc = TOC

    class Ctrl:
        def __init__(self, mode):
            self.state = type('S', (), {'mode': mode})()
            self.toc_checked_for_next_play = 'stale'

    def test_only_a_new_play_from_stop_gets_the_checked_toc(self):
        cases = [({'command': 'play', 'uid': 'x'}, Mode.STOPPED, self.Monitor(), TOC),
                 ({'command': 'play-selected'}, Mode.ERROR, self.Monitor(), TOC),
                 ({'command': 'pause'}, Mode.STOPPED, self.Monitor(), None),
                 ({'command': 'play'}, Mode.PLAYING, self.Monitor(), None),
                 ({'command': 'play'}, Mode.STOPPED, None, None)]
        for request, mode, monitor, expected in cases:
            with self.subTest(request=request, mode=mode):
                controller = self.Ctrl(mode)
                hand_checked_toc_to_next_play(controller, request, monitor)
                self.assertIs(controller.toc_checked_for_next_play, expected)


if __name__ == '__main__':
    unittest.main()
