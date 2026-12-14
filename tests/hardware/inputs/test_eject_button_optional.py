"""The player's EJECT button is optional; its position can become the speaker button."""
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest

from sonoscdplayer.hardware.inputs.event_engine import load_config
from sonoscdplayer.web.settings_read import _valid_config
from tools.display_preflight import _mapped_pins

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = (ROOT / 'config/interface.example.toml').read_text(encoding='utf-8')
# The drive's own eject button is used; the former EJECT button selects speakers.
EJECT_AS_SPEAKER_BUTTON = EXAMPLE.replace('eject = 20', 'eject = -1').replace(
    'speaker_select = -1', 'speaker_select = 20')


def load(text):
    with TemporaryDirectory() as folder:
        path = Path(folder) / 'interface.toml'
        path.write_text(text, encoding='utf-8')
        return load_config(path)


class EjectButtonOptionalTests(unittest.TestCase):
    def test_eject_pin_can_be_the_speaker_button(self):
        buttons = load(EJECT_AS_SPEAKER_BUTTON).buttons
        self.assertNotIn('eject', buttons)
        self.assertEqual(buttons['speaker_select'].pin, 20)

    def test_missing_or_empty_eject_means_not_installed(self):
        for value in ('eject = ""', '# no eject button'):
            with self.subTest(value=value):
                self.assertNotIn('eject', load(EXAMPLE.replace('eject = 20', value)).buttons)

    def test_unassigned_eject_cannot_have_own_settings(self):
        text = EXAMPLE.replace('eject = 20', 'eject = -1') + '\n[button_overrides.eject]\npull = "up"\n'
        with self.assertRaisesRegex(ValueError, 'unassigned eject'):
            load(text)

    def test_pin_check_and_web_settings_accept_it(self):
        pins, unknown = _mapped_pins({}, tomllib.loads(EJECT_AS_SPEAKER_BUTTON))
        self.assertEqual(pins[20], ['buttons.speaker_select'])
        self.assertFalse([line for line in unknown if 'eject' in line])
        self.assertTrue(_valid_config('buttons.eject', -1))
        self.assertFalse(_valid_config('buttons.power', -1))


if __name__ == '__main__':
    unittest.main()
