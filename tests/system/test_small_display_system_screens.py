"""Start and shutdown screens for SH1107 (128x64) and ST7735S (160x128)."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.ui.displays.system_screen_frames import (frame_geometry, native_frame_bytes,
                                                            system_screen_image)

ROOT = Path(__file__).resolve().parents[2]
SH1107 = DisplayPins(controller='sh1107', rotation=270, dc_pin=22, rst_pin=27)
ST7735S = DisplayPins(controller='st7735s', rotation=270, backlight_pin=9, dc_pin=22, rst_pin=27)


class FrameTests(unittest.TestCase):
    def test_every_controller_gets_frames_of_its_own_size(self):
        cases = ((DisplayPins(), (128, 128, 8192, 'gray4-packed')),
                 (DisplayPins(controller='ssd1351'), (128, 128, 32768, 'rgb565')),
                 (SH1107, (128, 64, 1024, 'mono1-vlsb')),
                 (ST7735S, (160, 128, 40960, 'rgb565')))
        for pins, geometry in cases:
            with self.subTest(controller=pins.controller):
                self.assertEqual(frame_geometry(pins), geometry)
                for name in ('start', 'wait', 'transition', 'reboot', 'final'):
                    for language in ('de', 'en'):
                        image = system_screen_image(name, language, pins)
                        self.assertEqual(len(native_frame_bytes(image, pins)), geometry[2])

    def test_low_panel_shows_icon_and_text_in_landscape(self):
        image = system_screen_image('wait', 'de', SH1107)
        self.assertEqual(image.size, (128, 64))
        self.assertIsNotNone(image.crop((0, 0, 128, 28)).getbbox())    # icon
        self.assertIsNotNone(image.crop((0, 32, 128, 64)).getbbox())   # text


class SplashTests(unittest.TestCase):
    def test_sh1107_splash_sends_parameters_with_dc_low(self):
        from tools.build_display_splash import build
        source = build(system_screen_image('start', 'de', SH1107), SH1107)
        lines = source.splitlines()
        self.assertIn('[dc 22]', lines[1])
        self.assertIn('oled 0xd3', lines)            # display offset command ...
        self.assertEqual(lines[lines.index('oled 0xd3') + 1], 'oled 0x60')  # ... value alone
        self.assertEqual(sum(1 for line in lines if line.startswith('oled [DATA_ONLY]')), 16)
        self.assertEqual(lines[-1], 'oled 0xaf')

    def test_no_splash_for_st7735s_yet(self):
        from tools.build_display_splash import build
        with self.assertRaisesRegex(ValueError, 'no firmware boot splash for st7735s'):
            build(system_screen_image('start', 'de', ST7735S), ST7735S)


@unittest.skipUnless(shutil.which('cc'), 'C compiler needed')
class ShutdownProgramTests(unittest.TestCase):
    def build(self, toml, script):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / 'player.toml'
        config.write_text(toml, encoding='utf-8')
        result = subprocess.run(
            ['sh', str(ROOT / 'tools' / script)], capture_output=True, text=True,
            env=os.environ | {'BUILD_DIR': folder.name, 'DISPLAY_CONFIG': str(config),
                              'SONOSCDPLAYER_CONFIG_DIR': str(Path(folder.name) / 'none'),
                              'SONOSCDPLAYER_STATE_DIR': str(Path(folder.name) / 'state')})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_display_program_and_final_hook_build_for_both(self):
        for toml, expected in (
                ('[display]\ncontroller = "sh1107"\nrotation = 270\ndc_pin = 22\nrst_pin = 27\n',
                 'backend=sh1107 128x64 format=mono1-vlsb size=1024'),
                ('[display]\ncontroller = "st7735s"\nrotation = 270\nbacklight_pin = 9\n'
                 'dc_pin = 22\nrst_pin = 27\n',
                 'backend=st7735s 160x128 format=rgb565 size=40960')):
            with self.subTest(expected=expected):
                self.assertIn(expected, self.build(toml, 'build_shutdown_renderer.sh'))
                self.assertIn('action=poweroff phase=final',
                              self.build(toml, 'build_final_shutdown_hook.sh'))


if __name__ == '__main__':
    unittest.main()
