"""Crisp display text: glyphs on whole pixels, no gaps such as "W iedergabe"."""
import unittest

from PIL import Image, ImageFont

from sonoscdplayer.ui.renderers.oled_128 import Renderer, font


def widest_gap(image):
    """Largest run of empty pixel columns between the first and last ink."""
    columns = [image.crop((x, 0, x + 1, image.height)).getbbox() is not None
               for x in range(image.width)]
    first, last = columns.index(True), len(columns) - 1 - columns[::-1].index(True)
    gap = run = 0
    for ink in columns[first:last + 1]:
        run = 0 if ink else run + 1
        gap = max(gap, run)
    return gap


class CrispSpacingTests(unittest.TestCase):
    def draw(self, text, size=9, bold=False):
        image = Image.new('RGB', (128, 16))
        Renderer(cover_mode='off').text(image, (0, 0), text, fill=(255, 255, 255), size=size,
                                        bold=bold, width=128, height=16)
        return image.convert('L')

    def test_no_gap_wider_than_the_normal_letter_spacing(self):
        # Letters stand two columns apart; fractional layout made "W iedergabe" three.
        for word in ('Wiedergabe', 'Wohnzimmer', 'Christmas', 'Various'):
            for size, bold in ((9, False), (11, True)):
                with self.subTest(word=word, size=size, bold=bold):
                    self.assertLessEqual(widest_gap(self.draw(word, size, bold)), 2)

    def test_measuring_and_drawing_use_the_same_layout(self):
        self.assertEqual(font(9).layout_engine, ImageFont.Layout.BASIC)
        self.assertEqual(font(11, True).layout_engine, ImageFont.Layout.BASIC)


if __name__ == '__main__':
    unittest.main()
