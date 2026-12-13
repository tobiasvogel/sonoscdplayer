"""Standard theme preview: same layout for every theme, English by default."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image, ImageColor

from sonoscdplayer.ui import theme_preview
from sonoscdplayer.ui.renderers import theme as themes
from sonoscdplayer.ui.renderers.theme import MODERN_HIFI, Theme

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import theme_preview as tool  # noqa: E402


def colors(image):
    return {color for _, color in image.convert('RGB').getcolors(1 << 20)}


class PreviewPageTests(unittest.TestCase):
    def test_eight_standard_screens_drawn_with_the_given_theme(self):
        shown = theme_preview.screens(Theme(accent='#3B82F6'))
        self.assertEqual([name for name, _ in shown],
                         ['Stopped', 'Playing', 'Main menu', 'Speakers', 'Volume', 'Power',
                          'Success', 'Warning'])
        self.assertTrue(all(image.size == (128, 128) for _, image in shown))
        self.assertIn(ImageColor.getrgb('#3B82F6'), colors(dict(shown)['Main menu']))

    def test_theme_is_used_without_changing_the_current_one(self):
        before = themes.current()
        theme_preview.screens(Theme(background='#200000'))
        self.assertIs(themes.current(), before)

    def test_every_theme_gets_a_page_of_the_same_size(self):
        default = theme_preview.sheet(MODERN_HIFI, title='Modern Hi-Fi', key='default', scale=1)
        other = theme_preview.sheet(Theme(accent='#3B82F6'), title='Blue', scale=1)
        self.assertEqual(default.size, other.size)
        self.assertIn(ImageColor.getrgb('#3B82F6'), colors(other))

    def test_english_by_default(self):
        stopped = dict(theme_preview.screens(MODERN_HIFI))['Stopped']
        german = dict(theme_preview.screens(MODERN_HIFI, language='de'))['Stopped']
        self.assertNotEqual(stopped.tobytes(), german.tobytes())


class ThemePreviewToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def run_tool(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(tool.main(list(argv)), 0)
        return out.getvalue()

    def test_all_themes_into_a_folder(self):
        text = self.run_tool('--all', '-d', str(self.dir), '--scale', '1')
        for name in ('default', 'blue', 'high-contrast'):
            self.assertIn(f'theme-{name}.png', text)
            with Image.open(self.dir / f'theme-{name}.png') as page:
                self.assertGreater(page.width, 4 * 128)
        self.assertNotIn('Warning', text)

    def test_theme_file_with_gray_warning(self):
        path = self.dir / 'dim.toml'
        path.write_text('name = "Dim"\n[colors]\naccent = "#808080"\nselection_text = "#707070"\n')
        text = self.run_tool(str(path), '-o', str(self.dir / 'dim.png'), '--scale', '1')
        self.assertIn('Warning (dim): accent and selection_text', text)
        self.assertTrue((self.dir / 'dim.png').is_file())

    def test_unknown_theme_and_output_with_several_themes_are_errors(self):
        for argv in (['nothing-here'], ['default', 'blue', '-o', 'x.png']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                with redirect_stderr(io.StringIO()):
                    tool.main(argv)


if __name__ == '__main__':
    unittest.main()
