"""M4b.4 read-only display preparation, no hardware dependencies."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('display_preflight', ROOT / 'tools/display_preflight.py')
preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preflight)


class DisplayPreflightTests(unittest.TestCase):
    def test_only_displays_of_the_display_service_are_checked(self):
        for key in ('st7735s', 'sh1107'):
            with self.assertRaisesRegex(ValueError, 'unknown display candidate'):
                preflight.preflight_lines({}, {}, key)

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
