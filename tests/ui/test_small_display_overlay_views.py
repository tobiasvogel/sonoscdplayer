"""Volume and network status on SH1107 and ST7735S are their own screens.

Both are "idle" screens; before, the small displays drew them as the player
status ("CD --", "No disc").
"""
import unittest

from sonoscdplayer.ui.menu.network_status import NetworkStatus
from sonoscdplayer.ui.renderers import compact_128x64, landscape_160x128
from sonoscdplayer.ui.renderers.semantic_status_parts import (information_rows,
                                                              is_player_status, volume_level)
from sonoscdplayer.ui.screens.semantic_screen import ScreenItem, SemanticScreen
from sonoscdplayer.ui.screens.semantic_views import network_status_screen, volume_screen


class Recorder:
    """Records every text a renderer draws."""

    def __init__(self, renderer):
        self.texts = []
        original = renderer._text

        def record(canvas, box, value, **options):
            if value:
                self.texts.append(str(value))
            return original(canvas, box, value, **options)
        renderer._text = record


class OverlayViewTests(unittest.TestCase):
    def test_which_screens_are_the_player_status(self):
        self.assertTrue(is_player_status(SemanticScreen('idle')))
        self.assertTrue(is_player_status(SemanticScreen('playback')))
        self.assertFalse(is_player_status(volume_screen(20)))
        self.assertFalse(is_player_status(network_status_screen(NetworkStatus())))
        self.assertEqual(volume_level(volume_screen(35)), 35)
        rows = information_rows(SemanticScreen('idle', screen_name='x', items=(
            ScreenItem('ssid', 'SSID: Player', value='Player'),
            ScreenItem('lan', 'Ethernet', value='up'))))
        self.assertEqual(rows, [('SSID: Player', None), ('Ethernet', 'up')])

    def test_small_displays_draw_volume_and_network_status(self):
        network = network_status_screen(NetworkStatus('connected', 'disconnected', 'ethernet',
                                                      True), language='en')
        for renderer in (compact_128x64.CompactRenderer(language='en'),
                         landscape_160x128.LandscapeRenderer(language='en')):
            with self.subTest(renderer=type(renderer).__name__):
                recorder = Recorder(renderer)
                renderer.render(volume_screen(35, language='en'))
                self.assertIn('35', recorder.texts)
                self.assertNotIn('No disc', ' '.join(recorder.texts).title())
                recorder.texts.clear()
                renderer.render(network)
                self.assertIn(network.heading, recorder.texts)
                self.assertFalse(any(text.startswith('CD ') for text in recorder.texts))


if __name__ == '__main__':
    unittest.main()
