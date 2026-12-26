"""Round 240x240 display (GC9A01): driver, renderer, frames and system screens."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from PIL import Image

from sonoscdplayer.hardware.displays.gc9a01 import (FRAME_BYTES, GC9A01, DisplayConfig,
                                                    image_to_frame)
from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.runtime import backend_for
from sonoscdplayer.ui.renderers.round_240 import (RoundRenderer, circle_half_width,
                                                  text_box_inside_circle)
from sonoscdplayer.ui.screens.semantic_screen import ScreenItem, SemanticScreen
from sonoscdplayer.ui.screens.semantic_views import (navigation_screen, power_menu_screen,
                                                     system_screen, volume_screen)

ROOT = Path(__file__).resolve().parents[2]
ROUND = DisplayPins(controller='gc9a01', backlight_pin=9, dc_pin=22, rst_pin=27)


class RecordingTransport:
    def __init__(self):
        self.events = []

    def open(self): self.events.append(('open',))
    def reset(self): self.events.append(('reset',))
    def command(self, payload): self.events.append(('command', payload))
    def data(self, payload): self.events.append(('data', payload))
    def close(self): self.events.append(('close',))


def playback(state, *, cover=None, elapsed=83, duration=245):
    items = [ScreenItem('album', 'album', value='Example Album'),
             ScreenItem('artist', 'artist', value='Example Artist'),
             ScreenItem('track_title', 'track', value='A New Day'),
             ScreenItem('track', 'track_number', value='1/16'),
             ScreenItem('speaker', 'speaker', value='Living Room'),
             ScreenItem('playback', 'playback', value=state)]
    if cover:
        items.append(ScreenItem('cover', 'cover', value=cover))
    if state != 'stopped':
        items += [ScreenItem('elapsed_seconds', 'e', value=str(elapsed)),
                  ScreenItem('duration_seconds', 'd', value=str(duration))]
    return SemanticScreen('playback', items=tuple(items))


def close_to(color, expected, tolerance=8):
    return all(abs(a - b) <= tolerance for a, b in zip(color, expected))


def ring_pixel(image, degrees):
    """Color on the progress ring, clockwise from 12 o'clock."""
    import math
    angle = math.radians(degrees - 90)
    return image.getpixel((round(120 + 115 * math.cos(angle)),
                           round(120 + 115 * math.sin(angle))))


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.transport = RecordingTransport()
        self.backlight = Mock()
        self.driver = GC9A01(self.transport, self.backlight, sleep=Mock(), brightness=128)

    def commands(self):
        return [event[1][0] for event in self.transport.events if event[0] == 'command']

    def test_open_initializes_and_keeps_the_light_off_until_a_picture_exists(self):
        self.driver.open()
        commands = self.commands()
        self.assertEqual(commands[:3], [0xEF, 0xEB, 0xFE])
        self.assertIn(0x21, commands)                          # inverted (IPS)
        self.assertLess(commands.index(0x11), commands.index(0x29))
        self.backlight.set_brightness.assert_called_with(128)
        self.backlight.set.assert_not_called()
        self.driver.show(image_to_frame(Image.new('RGB', (240, 240), 'red')))
        self.assertEqual(len(self.transport.events[-1][1]), FRAME_BYTES)
        self.assertEqual(self.transport.events[-1][1][:2], b'\xf8\x00')
        self.backlight.set.assert_called_with(True)

    def test_window_covers_the_whole_panel(self):
        self.driver.open()
        windows = [self.transport.events[i + 1][1] for i, event in enumerate(self.transport.events)
                   if event[0] == 'command' and event[1][0] in (0x2A, 0x2B)]
        self.assertTrue(windows)
        self.assertTrue(all(window == b'\x00\x00\x00\xef' for window in windows))

    def test_contrast_dims_and_standby_switches_the_light(self):
        self.driver.open()
        self.driver.set_contrast(40)
        self.backlight.set_brightness.assert_called_with(40)
        self.driver.set_display(False)
        self.backlight.set.assert_called_with(False)
        self.assertEqual(self.commands()[-1], 0x28)
        with self.assertRaises(ValueError):
            self.driver.set_contrast(300)

    def test_close_without_blanking_leaves_the_picture_lit(self):
        self.driver.open()
        self.driver.close(blank=False)
        self.backlight.release_lit.assert_called_once()
        self.backlight.close.assert_not_called()
        self.assertNotIn(0x28, self.commands())

    def test_settings(self):
        with self.assertRaises(ValueError):
            DisplayConfig(rotation=45)
        with self.assertRaises(ValueError):
            DisplayConfig(color_order='grb')
        spec = backend_for('gc9a01')
        self.assertEqual((spec.layout, spec.needs_backlight_pin, spec.boot_splash),
                         ('round_240', True, False))
        DisplayPins(controller='gc9a01', rotation=180, backlight_pin=9)
        with self.assertRaisesRegex(ValueError, 'backlight_pin'):
            DisplayPins(controller='gc9a01')


class RendererTests(unittest.TestCase):
    def setUp(self):
        self.renderer = RoundRenderer(language='de')

    def test_text_boxes_stay_inside_the_circle(self):
        self.assertEqual(circle_half_width(120), 119)
        self.assertLess(circle_half_width(2), 30)
        for top in range(10, 220, 10):
            x, y, width, height = text_box_inside_circle(top, 18)
            for corner_x, corner_y in ((x, y), (x + width, y), (x, y + height),
                                       (x + width, y + height)):
                self.assertLessEqual((corner_x - 120) ** 2 + (corner_y - 120) ** 2, 120 ** 2)

    def test_every_screen_draws_and_the_corners_stay_black(self):
        screens = [playback('playing'), playback('paused'), playback('stopped'),
                   navigation_screen('main', 0), power_menu_screen(1), volume_screen(35),
                   system_screen('wait'),
                   SemanticScreen('notice', message='Keine Lautsprecher gefunden',
                                  severity='warning', footer='Drücken zum Schliessen')]
        for screen in screens:
            with self.subTest(screen_name=screen.screen_name, kind=screen.kind):
                image = self.renderer.render(screen)
                self.assertEqual(image.size, (240, 240))
                for corner in ((0, 0), (239, 0), (0, 239), (239, 239)):
                    self.assertEqual(image.getpixel(corner), (0, 0, 0))
                self.assertIsNotNone(image.getbbox())

    def test_ring_shows_progress_in_the_state_color(self):
        theme = self.renderer.theme
        playing = self.renderer.render(playback('playing', elapsed=60, duration=240))
        paused = self.renderer.render(playback('paused', elapsed=60, duration=240))
        green = Image.new('RGB', (1, 1), theme.playing).getpixel((0, 0))
        orange = Image.new('RGB', (1, 1), theme.warning).getpixel((0, 0))
        self.assertTrue(close_to(ring_pixel(playing, 45), green))       # first quarter played
        self.assertFalse(close_to(ring_pixel(playing, 180), green))     # second half not yet
        self.assertTrue(close_to(ring_pixel(paused, 45), orange))
        stopped = ring_pixel(self.renderer.render(playback('stopped')), 45)
        self.assertFalse(close_to(stopped, green) or close_to(stopped, orange))

    def test_cover_is_shown_when_the_status_carries_one(self):
        with tempfile.TemporaryDirectory() as folder:
            cover = Path(folder) / 'cover.png'
            Image.new('RGB', (300, 300), (0, 0, 255)).save(cover)
            image = self.renderer.render(playback('playing', cover=str(cover)))
        self.assertEqual(image.getpixel((120, 75)), (0, 0, 255))
        without = self.renderer.render(playback('playing'))
        self.assertNotEqual(without.getpixel((120, 75)), (0, 0, 255))

    def test_focused_menu_row_is_highlighted(self):
        image = self.renderer.render(navigation_screen('main', 1))
        accent = Image.new('RGB', (1, 1), self.renderer.theme.accent).getpixel((0, 0))
        self.assertEqual(image.getpixel((40, 122)), accent)     # second row
        self.assertNotEqual(image.getpixel((40, 84)), accent)   # first row

    def test_stopped_status_uses_the_short_translation(self):
        from sonoscdplayer.ui.i18n import Translator
        self.assertEqual(Translator('de').translate('status.stopped_short'), 'Gestoppt')
        self.assertEqual(Translator('en').translate('status.stopped_short'), 'Stopped')


class FrameTests(unittest.TestCase):
    def test_status_frames_carry_the_cover(self):
        from sonoscdplayer.ui.displays.semantic_frames import (SemanticScreenToFrame,
                                                               renderer_for_layout)
        renderer = renderer_for_layout('round_240')
        self.assertIsInstance(renderer, RoundRenderer)
        seen = []
        bridge = SemanticScreenToFrame(renderer, lambda image: image)
        renderer.render = lambda screen, elapsed=None: seen.append(screen)
        from unittest.mock import patch
        from sonoscdplayer.ui.screens.model import DisplayModel
        model = DisplayModel(album='A', title='B', track=1, track_count=3, screen='playback',
                             playback='playing', cover='/tmp/cover.jpg')
        with patch('sonoscdplayer.ui.menu.player_adapter.project_status', return_value=model):
            bridge.from_player_status({})
        values = {item.key: item.value for item in seen[0].items}
        self.assertEqual(values.get('cover'), '/tmp/cover.jpg')

    def test_frames_and_pictures_fit_the_round_panel(self):
        from sonoscdplayer.ui.displays.semantic_frames import semantic_display_frames
        frames = semantic_display_frames(ROUND, backend_for('gc9a01'))
        self.assertEqual(frames.size, (240, 240))
        frame = frames.image_frame(Image.new('RGB', (128, 128), 'white'))
        self.assertEqual(len(frame.data) if hasattr(frame, 'data') else len(frame), FRAME_BYTES)

    def test_system_screens_are_drawn_for_the_round_panel(self):
        from sonoscdplayer.ui.displays.system_screen_frames import (frame_geometry,
                                                                    native_frame_bytes,
                                                                    system_screen_image)
        self.assertEqual(frame_geometry(ROUND), (240, 240, FRAME_BYTES, 'rgb565'))
        for name in ('start', 'wait', 'transition', 'reboot', 'final', 'safe'):
            for language in ('de', 'en'):
                image = system_screen_image(name, language, ROUND)
                self.assertEqual(image.size, (240, 240))
                self.assertEqual(len(native_frame_bytes(image, ROUND)), FRAME_BYTES)
                # Nothing outside the circle.
                for corner in ((10, 10), (229, 10), (10, 229), (229, 229)):
                    self.assertEqual(image.getpixel(corner), (0, 0, 0))

    def test_no_firmware_splash(self):
        from tools.build_display_splash import build
        from sonoscdplayer.ui.displays.system_screen_frames import system_screen_image
        with self.assertRaisesRegex(ValueError, 'no firmware boot splash for gc9a01'):
            build(system_screen_image('start', 'de', ROUND), ROUND)


@unittest.skipUnless(shutil.which('cc'), 'C compiler needed')
class ShutdownProgramTests(unittest.TestCase):
    def test_display_program_and_final_hook_build(self):
        toml = '[display]\ncontroller = "gc9a01"\nbacklight_pin = 9\ndc_pin = 22\nrst_pin = 27\n'
        for script, expected in (
                ('build_shutdown_renderer.sh', 'backend=gc9a01 240x240 format=rgb565 size=115200'),
                ('build_final_shutdown_hook.sh', 'action=poweroff phase=final')):
            with tempfile.TemporaryDirectory() as folder:
                config = Path(folder) / 'player.toml'
                config.write_text(toml, encoding='utf-8')
                result = subprocess.run(
                    ['sh', str(ROOT / 'tools' / script)], capture_output=True, text=True,
                    env=os.environ | {'BUILD_DIR': folder, 'DISPLAY_CONFIG': str(config),
                                      'SONOSCDPLAYER_CONFIG_DIR': str(Path(folder) / 'none'),
                                      'SONOSCDPLAYER_STATE_DIR': str(Path(folder) / 'state')})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(expected, result.stdout)


if __name__ == '__main__':
    unittest.main()
