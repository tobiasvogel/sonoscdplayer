"""Standby in the display service, the display drivers and the LEDs."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sonoscdplayer.hardware.displays.ssd1327 import SSD1327, Framebuffer
from sonoscdplayer.hardware.displays.ssd1351 import SSD1351
from sonoscdplayer.hardware.leds.led_service import LedRenderer, OutputConfig
from sonoscdplayer.hardware.leds.model import Network, Pattern, derive_led_state
from sonoscdplayer.ui import display_service
from sonoscdplayer.ui.standby import DisplayStandby, NOTIFY_SECONDS


class DisplayStandbyTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.standby = DisplayStandby(lambda: self.sent.append('wake'), clock=lambda: 0.0)

    def test_follows_the_player(self):
        self.assertFalse(self.standby.follow({'standby': False}, now=0))
        self.assertTrue(self.standby.follow({'standby': True}, now=1))
        self.assertFalse(self.standby.follow(None, now=2))       # player unreachable

    def test_first_key_only_wakes_and_tells_the_player(self):
        self.standby.follow({'standby': True}, now=0)
        self.assertTrue(self.standby.handle_button_event(now=10))
        self.assertFalse(self.standby.dark)
        self.assertEqual(self.sent, ['wake'])
        self.assertTrue(self.standby.handle_button_event(now=10.2))              # same turn of the knob
        self.assertFalse(self.standby.handle_button_event(now=11))               # now it acts
        # A status asked for before the wake arrived does not darken again.
        self.assertFalse(self.standby.follow({'standby': True}, now=11))
        self.assertTrue(self.standby.follow({'standby': True}, now=13))

    def test_held_gestures_wake_and_act(self):
        for name, event in (('power', 'long'), ('connect', 'settings'),
                            ('connect', 'setup_requested')):
            with self.subTest(name=name, event=event):
                standby = DisplayStandby(lambda: None)
                standby.follow({'standby': True}, now=0)
                self.assertFalse(standby.handle_button_event(name, event, now=1))
                self.assertFalse(standby.dark)
        for name, event in (('encoder', 'left'), ('encoder_sw', 'pressed'),
                            ('power', 'short'), ('connect', 'status')):
            with self.subTest(name=name, event=event):
                standby = DisplayStandby(lambda: None)
                standby.follow({'standby': True}, now=0)
                self.assertTrue(standby.handle_button_event(name, event, now=1))

    def test_keys_report_activity_at_most_every_notify_interval(self):
        for now in (0, 1, 2, NOTIFY_SECONDS + 1):
            self.assertFalse(self.standby.handle_button_event(now=now))
        self.assertEqual(self.sent, ['wake', 'wake'])

    def test_screens_that_must_stay_readable(self):
        self.assertFalse(self.standby.follow({'standby': True}, keep_on=True, now=0))
        self.assertEqual(self.sent, ['wake'])                    # keeps the timer back

    def test_unreachable_player_does_not_break_waking(self):
        def broken():
            raise OSError('gone')
        standby = DisplayStandby(broken)
        standby.follow({'standby': True}, now=0)
        self.assertTrue(standby.handle_button_event(now=1))
        self.assertFalse(standby.dark)

    def test_menu_request_darkens_at_once(self):
        self.standby.request()
        self.assertTrue(self.standby.dark)

    def test_screens_kept_on(self):
        class Menu:
            shutdown_screen = None
            power_menu = False
            setup = None

            def netsetup_snapshot(self):
                return self.setup
        menu = Menu()
        self.assertFalse(display_service.display_must_stay_on(None))
        self.assertFalse(display_service.display_must_stay_on(menu))
        from types import SimpleNamespace
        for attribute, value in (('shutdown_screen', 'transition'), ('power_menu', True),
                                 ('setup', SimpleNamespace(state='scanning'))):
            with self.subTest(attribute=attribute):
                menu = Menu()
                setattr(menu, attribute, value)
                self.assertTrue(display_service.display_must_stay_on(menu))

    def test_command_is_restricted(self):
        with self.assertRaises(ValueError):
            display_service.send_standby_command('/nonexistent', 'play')


class FakeMenu:
    def __init__(self, **kwargs):
        self.language = 'en'
        self.active = False
        self.events = []
        self.standby_action = kwargs.get('standby_action')
        self.choose_standby = False

    def poll(self):
        if self.choose_standby:
            self.choose_standby = False
            self.standby_action()

    def event(self, *args):
        self.events.append(args)
        return False

    def frame(self, _image_to_frame):
        return Framebuffer()


class ServiceLoopTests(unittest.TestCase):
    def run_service(self, statuses, events=(), choose_standby=False):
        menus, commands = [], []
        pending = list(events)

        def make_menu(**kwargs):
            menus.append(FakeMenu(**kwargs))
            menus[-1].choose_standby = choose_standby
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

        replies = iter(statuses)
        last = {}

        def status(*_args, **_kwargs):
            last['state'] = next(replies, last.get('state'))
            return last['state']

        with tempfile.TemporaryDirectory() as tmp, \
                patch('sonoscdplayer.ui.menu.interactive_menu.InteractiveMenu', make_menu), \
                patch('sonoscdplayer.ui.menu.ui_event_bridge.EventReceiver', Receiver), \
                patch.object(display_service, 'request_status', status), \
                patch.object(display_service, 'send_standby_command',
                             lambda _path, command: commands.append(command)), \
                redirect_stdout(io.StringIO()) as out:
            display_service.main([
                '--ui-modern', '--ui-events-socket', str(Path(tmp) / 'events.sock'),
                '--socket', str(Path(tmp) / 'player.sock'),
                '--seconds', '1.2', '--splash-seconds', '0', '--refresh-ms', '200'])
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.startswith('{')]
        return menus[0], commands, [line['standby'] for line in lines if 'standby' in line]

    @staticmethod
    def state(standby):
        return {'schema_version': 1, 'player': {'mode': 'STOPPED'}, 'standby': standby}

    def test_panel_follows_the_player(self):
        _, _, changes = self.run_service([self.state(False), self.state(True), self.state(False)])
        self.assertEqual(changes, [True, False])

    def test_key_while_dark_only_wakes(self):
        menu, commands, changes = self.run_service(
            [self.state(True), self.state(True)], events=[None, ('encoder', 'right')])
        self.assertEqual(changes[0], True)
        self.assertEqual(menu.events, [])
        self.assertIn('wake', commands)

    def test_menu_standby_tells_the_player(self):
        _, commands, _ = self.run_service([self.state(False)], choose_standby=True)
        self.assertEqual(commands, ['standby'])


class DriverTests(unittest.TestCase):
    def test_ssd1327_switches_the_panel(self):
        class GPIO:
            BCM, OUT, LOW, HIGH = 'BCM', 'OUT', 0, 1

            def setmode(self, *_a): pass
            def setup(self, *_a, **_k): pass
            def output(self, *_a): pass

        class SPI:
            def __init__(self):
                self.written = []

            def writebytes(self, data):
                self.written.append(list(data))
        spi = SPI()
        driver = SSD1327(spi=spi, gpio=GPIO(), sleep=lambda _s: None)
        with self.assertRaises(RuntimeError):
            driver.set_display(False)
        driver.open(adopt_existing=True)
        spi.written.clear()
        driver.set_display(False)
        driver.set_display(True)
        self.assertEqual(spi.written, [[0xae], [0xaf]])
        with self.assertRaises(ValueError):
            driver.set_display(1)

    def test_ssd1351_switches_the_panel(self):
        class Transport:
            def __init__(self):
                self.commands = []

            def open(self): pass
            def close(self): pass
            def reset(self): pass
            def data(self, _payload): pass

            def command(self, payload):
                self.commands.append(payload)
        transport = Transport()
        driver = SSD1351(transport, sleep=lambda _s: None)
        driver.open(adopt_existing=True)
        transport.commands.clear()
        driver.set_display(False)
        driver.set_display(True)
        self.assertEqual(transport.commands, [b'\xae', b'\xaf'])


class LedStandbyTests(unittest.TestCase):
    def status(self, mode='STOPPED', standby=True, **extra):
        return {'schema_version': 1, 'player': {'mode': mode}, 'standby': standby, **extra}

    def test_power_led_minimum_network_led_off(self):
        state = derive_led_state(self.status(), network=Network.CONNECTED)
        self.assertEqual((state.power.reason, state.power.pattern), ('standby', Pattern.STEADY))
        self.assertEqual(state.connection.pattern, Pattern.OFF)
        renderer = LedRenderer(OutputConfig(standby_brightness=0.02))
        self.assertEqual(renderer.tick(state, 0, brightness=0.8), (0.02, 0.0))

    def test_faults_and_shutdown_stay_visible(self):
        error = derive_led_state(self.status('ERROR'), network=Network.CONNECTED)
        self.assertEqual(error.power.pattern, Pattern.FAST_BLINK)
        drive = derive_led_state(self.status(disc={'mode': 'NO_DRIVE'}), network=Network.CONNECTED)
        self.assertEqual(drive.power.reason, 'drive_fault')
        stopping = derive_led_state(self.status(), network=Network.CONNECTED, shutting_down=True)
        self.assertEqual(stopping.power.reason, 'shutting_down')

    def test_awake_is_unchanged(self):
        state = derive_led_state(self.status(standby=False), network=Network.CONNECTED)
        self.assertEqual((state.power.reason, state.connection.reason),
                         ('operational', 'network_connected'))

    def test_brightness_is_validated(self):
        for value in (-0.1, 1.5, float('nan'), '0.1'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                OutputConfig(standby_brightness=value)


if __name__ == '__main__':
    unittest.main()
