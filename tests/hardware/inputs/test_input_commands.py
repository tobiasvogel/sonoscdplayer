"""Button command mapping and how a button event becomes a player command."""
import contextlib
import io
import unittest
from unittest.mock import patch
from sonoscdplayer.hardware.inputs.button_commands import map_event
from sonoscdplayer.hardware.inputs.button_service import handle_event



class ButtonMappingTests(unittest.TestCase):
    def test_supported_press(self):
        self.assertEqual(map_event('previous', 'pressed'), 'previous')
        self.assertEqual(map_event('skip', 'pressed'), 'next')
        self.assertEqual(map_event('stop', 'pressed'), 'stop')
        self.assertEqual(map_event('playpause', 'pressed'), 'playpause')
        self.assertEqual(map_event('eject', 'pressed'), 'eject')

    def test_release_and_unknown_controls_are_inert(self):
        for name in ('previous', 'skip', 'stop', 'playpause', 'eject', 'encoder_sw',
                     'encoder', 'power', 'connect', 'volume_up', 'volume_dn'):
            for event in ('released', 'right', 'left'):
                self.assertIsNone(map_event(name, event))
        for name in ('encoder_sw', 'power', 'connect', 'volume_up', 'volume_dn'):
            self.assertIsNone(map_event(name, 'pressed'))


class DispatchTests(unittest.TestCase):
    @patch('sonoscdplayer.hardware.inputs.button_service.send_command')
    def test_passive_never_sends(self, send):
        with contextlib.redirect_stdout(io.StringIO()):
            handle_event('stop', 'pressed')
            handle_event('playpause', 'pressed', commands=True)
        send.assert_not_called()

    def test_execute_only_on_supported_press(self):
        calls = []

        class Executor:
            def submit(self, command='playpause'):
                calls.append(command)

        with contextlib.redirect_stdout(io.StringIO()):
            for name, event in (('skip', 'pressed'), ('skip', 'released'),
                                ('encoder', 'right'), ('playpause', 'pressed')):
                handle_event(name, event, commands=True, execute=True,
                             playback_target_executor=Executor())
        self.assertEqual(calls, ['next', 'playpause'])

    def test_execute_without_the_selected_target_executor_is_refused(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
            handle_event('stop', 'pressed', commands=True, execute=True)


if __name__ == '__main__':
    unittest.main()
