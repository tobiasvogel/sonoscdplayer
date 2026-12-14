"""M4b.4 read-only display preparation, no hardware dependencies."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('display_preflight', ROOT / 'tools/display_preflight.py')
preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preflight)


class DisplayPreflightTests(unittest.TestCase):
    def test_every_display_of_the_display_service_is_checked(self):
        from sonoscdplayer.hardware.displays.runtime import BACKENDS
        self.assertEqual(set(preflight.CANDIDATES), set(BACKENDS))
        with self.assertRaisesRegex(ValueError, 'unknown display candidate'):
            preflight.preflight_lines({}, {}, 'epaper')

    def test_backlight_pin_of_the_proposed_display(self):
        interface = {'buttons': {'skip': 16}, 'encoder': {'encoder_a': 6, 'encoder_b': 26,
                                                          'encoder_sw': 5}}
        text = '\n'.join(preflight.preflight_lines(
            {}, interface, 'st7735s', proposed_display={'dc_pin': 22, 'rst_pin': 27,
                                                        'backlight_pin': 9}))
        self.assertIn('NOTE: backlight on BCM9', text)
        self.assertNotIn('CONFLICT', text)
        text = '\n'.join(preflight.preflight_lines(
            {}, interface, 'st7735s', proposed_display={'dc_pin': 22, 'rst_pin': 27,
                                                        'backlight_pin': 16}))
        self.assertIn('CONFLICT: proposed display backlight BCM16 overlaps buttons.skip', text)

    def test_conflict_with_a_button_is_reported(self):
        text = '\n'.join(preflight.preflight_lines(
            {'display': {'dc_pin': 22, 'rst_pin': 27}, 'led_outputs': {'power_pin': 12, 'connection_pin': 13}},
            {'buttons': {'volume_dn': 22}, 'encoder': {'encoder_a': 6, 'encoder_b': 26, 'encoder_sw': 5}},
            'ssd1351'))
        self.assertIn('CONFLICT: proposed display DC BCM22 overlaps buttons.volume_dn', text)
        self.assertIn('Pin audit: CONFLICT', text)

    def test_missing_inputs_never_assumed_free(self):
        text = '\n'.join(preflight.preflight_lines({}, None, 'ssd1327'))
        self.assertIn('UNKNOWN: interface.toml unavailable', text)

    def test_disabled_button_not_treated_as_gpio(self):
        text = '\n'.join(preflight.preflight_lines(
            {'display': {'dc_pin': 22, 'rst_pin': 27}},
            {'buttons': {'speaker_select': -1}, 'encoder': {'encoder_a': 6, 'encoder_b': 26, 'encoder_sw': 5}},
            'ssd1327'))
        self.assertNotIn('invalid BCM value for buttons.speaker_select', text)

    def test_reject_unknown_target(self):
        with self.assertRaisesRegex(ValueError, 'unknown display candidate'):
            preflight.preflight_lines({}, {}, 'epaper')


if __name__ == '__main__':
    unittest.main()
