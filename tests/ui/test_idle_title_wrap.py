"""Stopped: a long title wraps into the free line instead of being cut off."""
import unittest

from PIL import ImageDraw, Image

from sonoscdplayer.ui.renderers.oled_128 import Renderer, font, wrap_lines
from sonoscdplayer.ui.screens.model import DisplayModel

BOLD = font(11, True)


def width(text):
    left, _, right, _ = ImageDraw.Draw(Image.new('L', (1, 1))).textbbox((0, 0), text, font=BOLD)
    return right - left


class WrapLinesTests(unittest.TestCase):
    def test_short_title_stays_on_one_line(self):
        self.assertEqual(wrap_lines('Yesterday', BOLD, 96), ['Yesterday'])

    def test_breaks_between_words(self):
        lines = wrap_lines('Bohemian Rhapsody', BOLD, 96)
        self.assertEqual(lines, ['Bohemian', 'Rhapsody'])

    def test_too_long_ends_with_an_ellipsis(self):
        lines = wrap_lines('Sinfonie Nr. 9 d-Moll op. 125: IV. Presto – Allegro assai', BOLD, 96)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].endswith('…'))
        self.assertTrue(all(width(line) <= 96 for line in lines))

    def test_a_word_wider_than_a_line_is_split(self):
        lines = wrap_lines('Donaudampfschifffahrtsgesellschaftskapitän', BOLD, 96)
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(width(line) <= 96 for line in lines))
        self.assertTrue(lines[0].startswith('Donau'))

    def test_exactly_two_lines_get_no_ellipsis(self):
        lines = wrap_lines('Bohemian Rhapsody', BOLD, 96)
        self.assertFalse(any(line.endswith('…') for line in lines))


class IdleScreenTests(unittest.TestCase):
    def render(self, title, screen='idle', **extra):
        model = DisplayModel(screen=screen, album='Album', artist='Artist', title=title, track=3,
                             track_count=12, speaker='Room', disc_phase='STOPPED', **extra)
        return Renderer(cover_mode='off').render(model, elapsed=0).convert('L')

    @staticmethod
    def ink(image, top, bottom):
        return image.crop((28, top, 124, bottom)).getbbox() is not None

    def test_second_line_only_for_long_titles(self):
        self.assertFalse(self.ink(self.render('Yesterday'), 81, 97))
        self.assertTrue(self.ink(self.render('Bohemian Rhapsody (Remastered 2011)'), 81, 97))

    def test_status_line_stays_clear(self):
        long = self.render('Sinfonie Nr. 9 d-Moll op. 125: IV. Presto – Allegro assai')
        short = self.render('Yesterday')
        # Everything from the status line down is identical.
        self.assertEqual(long.crop((0, 97, 128, 128)).tobytes(), short.crop((0, 97, 128, 128)).tobytes())

    def test_playback_is_unchanged(self):
        image = self.render('Bohemian Rhapsody (Remastered 2011)', screen='playback',
                            playback='playing', elapsed_seconds=10, duration_seconds=200)
        # Time and progress bar where they always were, no second title line there.
        self.assertTrue(image.crop((6, 84, 123, 88)).getbbox())


if __name__ == '__main__':
    unittest.main()
