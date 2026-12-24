"""One failing frame (drawing or a menu action) does not end the display service."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sonoscdplayer.ui import display_service
from test_display_standby import FakeMenu


class MenuThatFailsOnce(FakeMenu):
    """A menu action with an unexpected bug: the first key press raises."""
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.failed = False

    def event(self, *args):
        if not self.failed:
            self.failed = True
            raise KeyError('bug in a menu action')
        return super().event(*args)


def run_display_service(menu_class, events, *, seconds='1.0'):
    menus = []
    pending = list(events)

    def make_menu(**kwargs):
        menus.append(menu_class(**kwargs))
        return menus[-1]

    class Receiver:
        def __init__(self, _path):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def receive(self):
            return pending.pop(0) if pending else None

    state = {'schema_version': 1, 'player': {'mode': 'STOPPED'}, 'standby': False}
    with tempfile.TemporaryDirectory() as tmp, \
            patch('sonoscdplayer.ui.menu.interactive_menu.InteractiveMenu', make_menu), \
            patch('sonoscdplayer.ui.menu.ui_event_bridge.EventReceiver', Receiver), \
            patch.object(display_service, 'request_status', lambda *_a, **_k: state), \
            patch.object(display_service, 'send_standby_command', lambda *_a: None), \
            redirect_stdout(io.StringIO()) as out:
        display_service.main([
            '--ui-modern', '--ui-events-socket', str(Path(tmp) / 'events.sock'),
            '--socket', str(Path(tmp) / 'player.sock'),
            '--seconds', seconds, '--splash-seconds', '0', '--refresh-ms', '200'])
    text = out.getvalue()
    lines = [json.loads(line) for line in text.splitlines() if line.startswith('{')]
    return menus[0], lines, text


class FrameErrorTests(unittest.TestCase):
    def test_a_failing_menu_action_is_logged_and_the_service_keeps_running(self):
        menu, lines, text = run_display_service(
            MenuThatFailsOnce, [('encoder', 'right'), None, None, ('encoder', 'left')])
        self.assertIn({'frame_failed': 'KeyError', 'error': "'bug in a menu action'"}, lines)
        self.assertIn('Traceback', text)
        # The next key press after the failure still reaches the menu.
        self.assertEqual(menu.events, [('encoder', 'left')])
        self.assertTrue(any(line.get('screen') == 'status' for line in lines))

    def test_display_hardware_failure_still_ends_the_service(self):
        failure = display_service.DisplayHardwareFailure('display write failed: EIO')
        self.assertIsInstance(failure, OSError)


class FrameFailureLogTests(unittest.TestCase):
    def test_first_failure_with_traceback_then_one_line_a_minute(self):
        logged = []
        log = display_service.FrameFailureLog(log=lambda text, **_: logged.append(text))
        for second in range(0, 125):
            try:
                raise ValueError('broken frame')
            except ValueError as exc:
                log.report(exc, float(second))
        summaries = [json.loads(line) for line in logged if line.startswith('{')]
        self.assertEqual(summaries[0], {'frame_failed': 'ValueError', 'error': 'broken frame'})
        self.assertEqual([entry.get('count') for entry in summaries[1:]], [61, 121])
        self.assertEqual(sum('Traceback' in line for line in logged), 1)


if __name__ == '__main__':
    unittest.main()
