"""Only displays the player can drive are display candidates."""
import unittest
from sonoscdplayer.ui.displays.profiles import PROFILES, profile_for


class DisplayCandidateTests(unittest.TestCase):
    def test_four_color_epaper_is_not_a_player_display_candidate(self):
        self.assertNotIn('epaper_200x200_4color', PROFILES)
        with self.assertRaises(KeyError):
            profile_for('epaper_200x200_4color')

    def test_oled_and_lcd_candidates_remain_available(self):
        for key in ('ssd1327_128x128', 'sh1107_64x128', 'st7735s_128x160'):
            self.assertEqual(profile_for(key).profile_name, key)


if __name__ == '__main__':
    unittest.main()
