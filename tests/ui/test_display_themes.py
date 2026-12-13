"""Display themes: TOML files with named color roles, always falling back."""
from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageColor

from sonoscdplayer.ui.config import load_ui_config
from sonoscdplayer.ui.notices.notice import Notice
from sonoscdplayer.ui.notices.render import NoticeRenderer
from sonoscdplayer.ui.renderers import theme as themes
from sonoscdplayer.ui.renderers.oled_128 import Renderer
from sonoscdplayer.ui.screens.model import DisplayModel
from sonoscdplayer.ui.renderers.theme import (MODERN_HIFI, ROLES, Theme, available_themes,
                                              gray_conflicts, gray_level, load_theme,
                                              load_theme_file)


class ThemeFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.users = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, text):
        (self.users / f'{name}.toml').write_text(text, encoding='utf-8')

    def load(self, name):
        return load_theme(name, users=self.users)

    def test_built_in_default_file_matches_the_current_colors(self):
        self.assertEqual(self.load('default'), MODERN_HIFI)

    def test_named_roles_and_missing_roles_from_the_default(self):
        self.write('blue', 'name = "Blau"\n[colors]\naccent = "#3b82f6"\nprimary = "#FFFFFF"\n')
        theme = self.load('blue')
        self.assertEqual((theme.accent, theme.primary), ('#3B82F6', '#FFFFFF'))
        self.assertEqual(theme.background, MODERN_HIFI.background)

    def test_invalid_values_and_unknown_roles_are_skipped(self):
        self.write('bad', '[colors]\naccent = "blue"\nsurface = 12\nborder = "#FFFFFF"\n'
                          'playing = "#00ff00"\n')
        with self.assertLogs(level='WARNING') as logs:
            theme = self.load('bad')
        self.assertEqual(theme, Theme(playing='#00FF00'))
        self.assertEqual(len(logs.records), 3)

    def test_missing_unreadable_or_unsafe_names_give_the_default(self):
        self.write('broken', '[colors\naccent = ')
        for name in ('missing', 'broken', '../default', '', None):
            with self.subTest(name=name), self.assertLogs(level='WARNING'):
                self.assertEqual(self.load(name), MODERN_HIFI)

    def test_own_theme_replaces_a_built_in_one_of_the_same_name(self):
        self.write('default', '[colors]\nbackground = "#101010"\n')
        self.assertEqual(self.load('default').background, '#101010')

    def test_available_themes_lists_built_in_and_own(self):
        self.write('blue', 'name = "Blau"\n[colors]\n')
        self.write('plain', '[colors]\n')
        found = available_themes(users=self.users)
        self.assertEqual(found['default'], 'Modern Hi-Fi')
        self.assertEqual((found['blue'], found['plain']), ('Blau', 'plain'))

    def test_every_role_is_documented_in_the_default_file(self):
        text = (themes.BUILTIN_DIR / 'default.toml').read_text(encoding='utf-8')
        for role in ROLES:
            self.assertIn(f'\n{role} ', text)


class BuiltInThemes(unittest.TestCase):
    def test_every_built_in_theme_is_complete_and_readable_in_gray(self):
        for path in sorted(themes.BUILTIN_DIR.glob('*.toml')):
            with self.subTest(theme=path.stem):
                text = path.read_text(encoding='utf-8')
                self.assertIn('name = ', text)
                for role in ROLES:
                    self.assertIn(f'\n{role} ', text)
                self.assertEqual(gray_conflicts(load_theme_file(path)), [])

    def test_gray_conflicts_name_roles_too_close_on_ssd1327(self):
        theme = Theme(accent='#808080', selection_text='#707070')
        self.assertEqual(gray_level('#FFFFFF'), 15)
        self.assertIn(('accent', 'selection_text', 8, 7), gray_conflicts(theme))

    def test_theme_file_errors_are_raised_for_the_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'x.toml'
            path.write_text('[colors', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_theme_file(path)


class ThemeConfig(unittest.TestCase):
    def config(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ui.toml'
            path.write_text(text, encoding='utf-8')
            return load_ui_config(path)

    def test_theme_name_from_ui_toml(self):
        self.assertEqual(self.config('[ui]\n').theme, 'default')
        self.assertEqual(self.config('[ui]\ntheme = "blue"\n').theme, 'blue')
        with self.assertLogs(level='WARNING'):
            self.assertEqual(self.config('[ui]\ntheme = "../x"\n').theme, 'default')


class CurrentTheme(unittest.TestCase):
    def setUp(self):
        self.addCleanup(themes.use, themes.current())

    def test_renderers_without_a_theme_use_the_current_one(self):
        red = Theme(background='#200000')
        themes.use(red)
        self.assertIs(Renderer().theme, red)
        image = Renderer(cover_mode='off').render(DisplayModel(disc_present=False))
        self.assertEqual(image.getpixel((2, 100)), ImageColor.getrgb('#200000'))
        notice = NoticeRenderer().render(Notice('network.setup_requested'))
        self.assertEqual(notice.getpixel((1, 1)), ImageColor.getrgb('#200000'))

    def test_only_themes_are_accepted(self):
        with self.assertRaises(TypeError):
            themes.use({'accent': '#FFFFFF'})


if __name__ == '__main__':
    unittest.main()
