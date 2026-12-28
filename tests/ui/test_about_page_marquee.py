"""About page on the 128x128 OLED: long values scroll instead of being cut off."""
import unittest
from unittest.mock import patch

from sonoscdplayer.ui.menu.navigation_pages import NavigationRenderer
from sonoscdplayer.ui.screens.semantic_views import SemanticScreen, ScreenItem
from sonoscdplayer.ui.renderers.oled_128_screens import render_screen

LONG_DRIVE_NAME = 'ExampleVendor Slim Portable External DVD-RW Drive Model 1234'


def about_screen_with_drive_name(drive_name):
    """About page with one short and one long value."""
    return SemanticScreen(
        'idle', heading='About', screen_name='about',
        items=(ScreenItem('about.0', 'Version', value='1.0.0'),
               ScreenItem('about.1', 'Drive', value=drive_name)),
        status='1/2', footer='')


def render_about_page_at(elapsed_seconds, drive_name=LONG_DRIVE_NAME):
    """Pixels of the about page with the marquee clock fixed at ``elapsed_seconds``."""
    renderer = NavigationRenderer(language='en')
    with patch('sonoscdplayer.ui.renderers.oled_128.MARQUEE_CLOCK.elapsed',
               return_value=elapsed_seconds):
        image = render_screen(about_screen_with_drive_name(drive_name), renderer=renderer,
                              navigation_renderer=renderer)
    return image.tobytes()


class AboutPageMarqueeTests(unittest.TestCase):
    def test_long_drive_name_scrolls_over_time(self):
        self.assertNotEqual(render_about_page_at(0), render_about_page_at(5))

    def test_short_values_stay_still(self):
        self.assertEqual(render_about_page_at(0, drive_name='DVD-RW'),
                         render_about_page_at(5, drive_name='DVD-RW'))


if __name__ == '__main__':
    unittest.main()
