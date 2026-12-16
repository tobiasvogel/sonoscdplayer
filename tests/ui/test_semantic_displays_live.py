"""SH1107 and ST7735S as live player displays (drawn from semantic screens)."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from PIL import Image

from sonoscdplayer.hardware.displays.frames import frame_to_image
from sonoscdplayer.hardware.displays.pins import DisplayPins, load_display_pins
from sonoscdplayer.hardware.displays.runtime import BACKENDS, backend_for
from sonoscdplayer.hardware.displays.sh1107 import DisplayConfig as SH1107Config
from sonoscdplayer.hardware.displays.sh1107 import image_to_frame as sh1107_frame
from sonoscdplayer.hardware.displays.sh1107_backend import SH1107Backend
from sonoscdplayer.hardware.displays.st7735s import DisplayConfig as ST7735SConfig
from sonoscdplayer.hardware.displays.st7735s import image_to_frame as st7735s_frame
from sonoscdplayer.hardware.displays.st7735s_backend import ST7735SBackend
from sonoscdplayer.ui.displays.semantic_frames import semantic_display_frames

SH1107 = DisplayPins(controller='sh1107', rotation=90)
ST7735S = DisplayPins(controller='st7735s', rotation=270, backlight_pin=9)
IDLE = {'schema_version': 1, 'sonos': {'owned': False},
        'player': {'mode': 'STOPPED', 'track': 3, 'track_count': 12, 'error': None}}


class RecordingTransport:
    def __init__(self):
        self.events = []

    def open(self): self.events.append(('open',))
    def reset(self): self.events.append(('reset',))
    def command(self, payload): self.events.append(('command', bytes(payload)))
    def data(self, payload): self.events.append(('data', len(payload)))
    def close(self): self.events.append(('close',))


class RecordingBacklight:
    def __init__(self):
        self.events = []

    def open(self): self.events.append('open')
    def set(self, on): self.events.append(('set', on))
    def set_brightness(self, value): self.events.append(('brightness', value))
    def release_lit(self): self.events.append('release_lit')
    def close(self): self.events.append('close')


class DisplaySettingsTests(unittest.TestCase):
    def test_both_controllers_are_registered_for_landscape(self):
        self.assertEqual(backend_for('sh1107').layout, 'compact_128x64')
        self.assertEqual(backend_for('st7735s').layout, 'landscape_160x128')
        self.assertTrue(backend_for('sh1107').boot_splash)
        self.assertFalse(backend_for('st7735s').boot_splash)
        self.assertTrue(all(spec.shutdown_screens for spec in BACKENDS.values()))

    def test_rotation_and_backlight_rules(self):
        for values, message in (
                ({'controller': 'sh1107'}, 'rotation for sh1107 must be 90 or 270'),
                ({'controller': 'st7735s', 'rotation': 270}, 'needs backlight_pin'),
                ({'controller': 'ssd1351', 'backlight_pin': 9}, 'no separate backlight'),
                ({'controller': 'st7735s', 'rotation': 90, 'backlight_pin': 10}, 'SPI0'),
                ({'controller': 'ssd1327', 'rotation': 90}, 'must be 0')):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, message):
                DisplayPins(**values)
        self.assertEqual(ST7735S.backlight_pin, 9)

    def test_backlight_pin_is_read_from_player_toml(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'player.toml'
            path.write_text('[display]\ncontroller = "st7735s"\nrotation = 90\n'
                            'backlight_pin = 9\n', encoding='utf-8')
            self.assertEqual(load_display_pins(path).backlight_pin, 9)


class BackendTests(unittest.TestCase):
    def test_sh1107_standby_close_and_recovery(self):
        transport = RecordingTransport()
        driver = SH1107Backend(transport, SH1107Config(rotation=90), sleep=Mock())
        driver.open(adopt_existing=True)
        driver.set_display(False)
        driver.set_display(True)
        self.assertEqual(transport.events[-2:], [('command', b'\xae'), ('command', b'\xaf')])
        frame = sh1107_frame(Image.new('1', (128, 64)), SH1107Config(rotation=90))
        driver.recover_once(frame, contrast=40)
        self.assertIn(('command', bytes((0x81, 40))), transport.events)
        transport.events.clear()
        driver.close(blank=False)
        self.assertEqual(transport.events, [('close',)])

    def test_st7735s_standby_switches_panel_and_backlight(self):
        transport, backlight = RecordingTransport(), RecordingBacklight()
        driver = ST7735SBackend(transport, backlight, ST7735SConfig(rotation=270), sleep=Mock())
        driver.open()
        driver.show(st7735s_frame(Image.new('RGB', (160, 128)), ST7735SConfig(rotation=270)))
        driver.set_contrast(10)                     # an LCD dims its backlight instead
        self.assertIn(('brightness', 10), backlight.events)
        driver.set_display(False)
        driver.set_display(True)
        self.assertEqual(backlight.events[-2:], [('set', False), ('set', True)])
        self.assertIn(('command', b'\x28'), transport.events)
        transport.events.clear()
        backlight.events.clear()
        driver.close(blank=False)
        self.assertEqual((transport.events, backlight.events), ([('close',)], ['release_lit']))


class FrameTests(unittest.TestCase):
    def frames(self, pins):
        return semantic_display_frames(pins, backend_for(pins.controller))

    def test_status_notice_system_and_image_frames_fit_the_panel(self):
        for pins, size, pixel_format in ((SH1107, (128, 64), 'mono1-vlsb'),
                                         (ST7735S, (160, 128), 'rgb565')):
            frames = self.frames(pins)
            for frame in (frames.status_frame(IDLE, language='en'),
                          frames.status_frame(None),
                          frames.notice_frame('status.drive_waking'),
                          frames.system_frame('start'),
                          frames.image_frame(Image.new('L', (128, 128), 255))):
                with self.subTest(controller=pins.controller):
                    self.assertEqual((frame.width, frame.height, frame.pixel_format),
                                     (*size, pixel_format))
                    self.assertEqual(frame_to_image(frame).size, size)

    def test_title_fallback_follows_the_language(self):
        frames = self.frames(SH1107)
        german = frames.status_frame(IDLE, language='de').data
        english = frames.status_frame(IDLE, language='en').data
        self.assertNotEqual(german, english)

    def test_invalid_status_shows_a_notice(self):
        frames = self.frames(ST7735S)
        broken = frames.status_frame({'player': 'nonsense'}, language='de')
        self.assertEqual(broken.data,
                         frames.notice_frame('status.invalid_player_status', severity='error').data)

    def test_screen_owned_elsewhere_keeps_the_last_picture(self):
        frames = self.frames(SH1107)
        shown = frames.status_frame(IDLE)
        menu = Mock(power_menu=False, shutdown_screen=None, active=True, language='de')
        menu.semantic_screen.return_value = None
        menu.netsetup_snapshot.return_value = None
        self.assertEqual(frames.menu_frame(menu), shown)


class BootConfigTests(unittest.TestCase):
    def test_backlight_on_bcm9_frees_miso(self):
        from tools import boot_config
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'player.toml'
            path.write_text('[display]\ncontroller = "st7735s"\nrotation = 90\n'
                            'backlight_pin = 9\ndc_pin = 22\nrst_pin = 27\n', encoding='utf-8')
            lines = boot_config.desired_lines(path)
        self.assertIn('dtoverlay=spi0-1cs,no_miso', lines)
        text = boot_config.update('dtparam=spi=on\ndtoverlay=spi0-1cs,no_miso\n', lines)
        self.assertEqual(text.count('no_miso'), 1)
        with self.assertRaises(boot_config.ConflictError):
            boot_config.update('dtoverlay=spi0-2cs\n', lines)

    def test_configure_offers_every_controller_with_its_needs(self):
        from tools.configure import controller_defaults
        staged = {'rotation': 0, 'color_order': 'bgr', 'backlight_pin': -1}
        self.assertEqual(controller_defaults('st7735s', staged), {'rotation': 270, 'backlight_pin': 9})
        self.assertEqual(controller_defaults('sh1107', staged), {'rotation': 270, 'color_order': 'rgb'})
        self.assertEqual(controller_defaults('gc9a01', staged), {'backlight_pin': 9})
        self.assertEqual(controller_defaults('hd44780_16x2', {**staged, 'interface': 'spi'}),
                         {'interface': 'i2c', 'color_order': 'rgb'})
        self.assertEqual(set(BACKENDS), {'ssd1327', 'ssd1351', 'sh1107', 'st7735s', 'gc9a01',
                                         'hd44780_16x2', 'hd44780_20x4'})


if __name__ == '__main__':
    unittest.main()
