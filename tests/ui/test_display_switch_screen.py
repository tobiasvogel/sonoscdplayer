"""The one-time instruction screen at the power-off after a display switch."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from sonoscdplayer.ui import system_screens
from sonoscdplayer.ui.display_service import show_display_switch_on_exit
from sonoscdplayer.ui.i18n import Translator, available_languages
from sonoscdplayer.ui.menu.interactive_menu import InteractiveMenu


class DisplaySwitchScreenTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.marker = Path(directory.name) / 'display-switch'
        patcher = mock.patch.object(system_screens, 'DISPLAY_SWITCH_MARKER', self.marker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_marker_decides(self):
        self.assertFalse(system_screens.display_switch_pending(self.marker))
        self.marker.touch()
        self.assertTrue(system_screens.display_switch_pending(self.marker))

    def test_fits_in_every_language_gray_and_color(self):
        for language in available_languages():
            with self.subTest(language=language):
                translate = Translator(language).translate
                self.assertNotEqual(translate('system.display_switch.title'), 'system.display_switch.title')
                gray = system_screens.display_switch_image(language)
                rgb = system_screens.display_switch_image(language, grayscale=False)
                self.assertEqual((gray.size, gray.mode), ((128, 128), 'L'))
                self.assertEqual((rgb.size, rgb.mode), ((128, 128), 'RGB'))
                # text in the body, nothing touching the outer columns
                self.assertIsNotNone(gray.crop((0, 24, 128, 128)).getbbox())
                left, _, right, _ = gray.getbbox()
                self.assertGreaterEqual(left, system_screens.TEXT_MARGIN - 1)
                self.assertLessEqual(right, 128 - system_screens.TEXT_MARGIN + 1)

    def test_power_off_from_the_menu_shows_the_instruction_only_when_pending(self):
        expected = system_screens.display_switch_image('de').tobytes()
        for pending, screen in ((False, 'transition'), (True, 'transition'), (True, 'reboot')):
            with self.subTest(pending=pending, screen=screen):
                self.marker.unlink(missing_ok=True)
                if pending:
                    self.marker.touch()
                menu = InteractiveMenu(language='de')
                menu._show_shutdown_screen(screen)
                frame = menu.frame(lambda image: image.tobytes())
                self.assertEqual(frame == expected, pending and screen == 'transition')

    def test_exit_writes_the_instruction_only_when_pending(self):
        written = []
        self.assertFalse(show_display_switch_on_exit(
            written.append, lambda image: image.mode, color=False, language='en'))
        self.assertEqual(written, [])
        self.marker.touch()
        self.assertTrue(show_display_switch_on_exit(
            written.append, lambda image: image.mode, color=True, language='en'))
        self.assertEqual(written, ['RGB'])

    def test_exit_never_fails_on_the_instruction(self):
        self.marker.touch()

        def broken(_frame):
            raise OSError('spi gone')
        self.assertFalse(show_display_switch_on_exit(
            broken, lambda image: image, color=False, language='de'))


if __name__ == '__main__':
    unittest.main()
