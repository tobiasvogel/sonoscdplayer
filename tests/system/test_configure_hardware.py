"""First-install wiring configuration, with no GPIO or service access."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools import configure_hardware as hardware

PLAYER = '''[display]
controller = "ssd1327"
dc_pin = 25
rst_pin = 24
ambient_auto = true

[led_outputs]
power_pin = 12
connection_pin = 13

[led_outputs.ambient]
enabled = true

[metadata]
enabled = false # keep this comment
'''
INTERFACE = '''[buttons]
power = 17
connect = 21
eject = 20
previous = 15
stop = 18
playpause = 14
skip = 16
volume_up = 27
volume_dn = 22
speaker_select = -1

[encoder]
encoder_a = 6
encoder_b = 26
encoder_sw = 5

[input_defaults]
pull = "off"
active_level = "high"

[encoder_input]
pull = "off"
active_level = "low"
'''


def scripted(answers):
    return lambda prompt: next((value for prefix, value in answers.items()
                                if prompt.startswith(prefix)), '')


class WiringValidationTests(unittest.TestCase):
    def test_reference_mapping(self):
        self.assertIn('  Pin audit: NO KNOWN CONFLICTS', hardware.validate(PLAYER, INTERFACE))

    def test_reject_display_collision_with_button(self):
        with self.assertRaisesRegex(ValueError, 'overlaps buttons.volume_dn'):
            hardware.validate(PLAYER.replace('dc_pin = 25', 'dc_pin = 22'), INTERFACE)

    def test_reject_led_collision(self):
        with self.assertRaisesRegex(ValueError, 'overlaps led_outputs.power_pin'):
            hardware.validate(PLAYER.replace('dc_pin = 25', 'dc_pin = 12'), INTERFACE)

    def test_reject_reserved_bus(self):
        with self.assertRaisesRegex(ValueError, 'reserved for I2C1'):
            hardware.validate(PLAYER, INTERFACE.replace('power = 17', 'power = 3'))

    def test_reject_unknown_miso(self):
        with self.assertRaisesRegex(ValueError, 'no_miso'):
            hardware.validate(PLAYER, INTERFACE.replace('power = 17', 'power = 9'))

    def test_reject_unsupported_controller(self):
        with self.assertRaises(ValueError):
            hardware.validate(PLAYER.replace('ssd1327', 'sh1107'), INTERFACE)

    def test_reject_duplicate_encoder_pin(self):
        with self.assertRaisesRegex(ValueError, 'Duplicate GPIO'):
            hardware.validate(PLAYER, INTERFACE.replace('encoder_b = 26', 'encoder_b = 6'))

    def test_reject_invalid_led_settings(self):
        with self.assertRaisesRegex(ValueError, 'LED outputs'):
            hardware.validate(PLAYER.replace('power_pin = 12', 'power_pin = 19'), INTERFACE)

    def test_reject_invalid_input_electrical_settings(self):
        with self.assertRaisesRegex(ValueError, 'Invalid active_level'):
            hardware.validate(PLAYER, INTERFACE.replace('active_level = "high"', 'active_level = "invalid"'))

    def test_reject_missing_required_button(self):
        with self.assertRaises((KeyError, ValueError)):
            hardware.validate(PLAYER, INTERFACE.replace('power = 17\n', ''))


class StagedConfigurationTests(unittest.TestCase):
    def edit(self, answers=None, sensor=False):
        return hardware.configure(PLAYER, INTERFACE, sensor=sensor,
                                  read=scripted(answers or {}), out=lambda _: None)

    def test_coordinated_display_and_button_change(self):
        player, interface = self.edit({'display.controller': 'ssd1351', 'display.dc_pin': '22',
                                       'display.rst_pin': '27', 'buttons.volume_up': '24',
                                       'buttons.volume_dn': '25', 'display.rotation': '90',
                                       'display.color_order': 'bgr'})
        self.assertIn('  Pin audit: NO KNOWN CONFLICTS', hardware.validate(player, interface))
        self.assertEqual(tomllib.loads(player)['display']['rotation'], 90)
        self.assertIn('enabled = false # keep this comment', player)
        self.assertEqual(tomllib.loads(interface)['buttons']['volume_dn'], 25)

    def test_no_sensor_disables_both_ambient_options(self):
        player, interface = self.edit()
        parsed = tomllib.loads(player)
        self.assertFalse(parsed['display']['ambient_auto'])
        self.assertFalse(parsed['led_outputs']['ambient']['enabled'])
        hardware.validate(player, interface)

    def test_sensor_keeps_explicit_ambient_choices(self):
        player, interface = self.edit(sensor=True)
        self.assertTrue(tomllib.loads(player)['display']['ambient_auto'])
        self.assertTrue(tomllib.loads(player)['led_outputs']['ambient']['enabled'])
        hardware.validate(player, interface)

    def test_led_mapping_is_swapped_as_pair(self):
        player, interface = self.edit({'led_outputs.power_pin': '13'})
        self.assertEqual(tomllib.loads(player)['led_outputs']['connection_pin'], 12)
        hardware.validate(player, interface)

    def test_shift_register_and_mixed_electrical_configuration(self):
        answers = {'Additional 74HC165': 'panel', 'shift_registers.panel.load_pin': '17',
                   'shift_registers.panel.clock_pin': '21', 'shift_registers.panel.data_pin': '20',
                   'shift_registers.panel.chips': '2', 'Buttons needing individual': 'previous',
                   'button_overrides.previous.pull': 'up', 'button_overrides.previous.active_level': 'low'}
        for number, name in enumerate(hardware.BUTTON_NAMES):
            if name not in ('previous', 'speaker_select'):
                answers['buttons.' + name] = f'panel:{number}'
        player, interface = self.edit(answers)
        hardware.validate(player, interface)
        parsed = tomllib.loads(interface)
        self.assertEqual(parsed['shift_registers']['panel']['chips'], 2)
        self.assertEqual(parsed['buttons']['power'], 'panel:0')
        self.assertEqual(parsed['button_overrides']['previous']['pull'], 'up')
        self.assertEqual(parsed['buttons']['previous'], 15)

    def test_duplicate_shift_register_channel_rejected(self):
        answers = {'Additional 74HC165': 'panel', 'shift_registers.panel.load_pin': '17',
                   'shift_registers.panel.clock_pin': '21', 'shift_registers.panel.data_pin': '20',
                   'buttons.power': 'panel:0', 'buttons.connect': 'panel:0', 'buttons.eject': 'panel:2'}
        player, interface = self.edit(answers)
        with self.assertRaisesRegex(ValueError, 'Duplicate GPIO'):
            hardware.validate(player, interface)

    def test_new_register_requires_physical_pins(self):
        with self.assertRaisesRegex(ValueError, 'load_pin is required'):
            self.edit({'Additional 74HC165': 'panel'})


class InitialInstallationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.paths = (self.base / 'player.toml', self.base / 'interface.toml')
        self.originals = (PLAYER.encode(), INTERFACE.encode())
        for path, raw in zip(self.paths, self.originals):
            path.write_bytes(raw)
            path.chmod(0o640)

    def test_initial_guard_refuses_installed_units(self):
        unit = self.base / 'etc/systemd/system/sonoscdplayer-oled.service'
        unit.parent.mkdir(parents=True)
        unit.touch()
        with self.assertRaisesRegex(ValueError, 'Existing hardware installation'):
            hardware.assert_initial_installation(self.base)

    def test_initial_guard_refuses_shutdown_renderer(self):
        renderer = self.base / 'usr/local/libexec/sonoscdplayer-shutdown-display'
        renderer.parent.mkdir(parents=True)
        renderer.touch()
        with self.assertRaisesRegex(ValueError, 'Existing hardware installation'):
            hardware.assert_initial_installation(self.base)

    def test_initial_guard_accepts_fresh_system(self):
        hardware.assert_initial_installation(self.base)

    def test_symlink_config_is_refused(self):
        target = self.base / 'other'
        self.paths[0].rename(target)
        self.paths[0].symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'regular files'):
            hardware.check_config_files(self.paths)

    def test_preview_uses_existing_wizard_entrypoint_without_writes(self):
        result = subprocess.run([sys.executable, '-I', '-B', str(ROOT / 'tools/configure.py'),
                                 '--initial-hardware', '--sensor', 'yes'],
                                env=dict(os.environ, SONOSCDPLAYER_CONFIG_DIR=str(self.base)),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Preview only', result.stdout)
        self.assertEqual(tuple(path.read_bytes() for path in self.paths), self.originals)

    def invoke(self, answer):
        with patch.object(hardware, 'player_config', return_value=self.paths[0]), \
                patch.object(hardware, 'interface_config', return_value=self.paths[1]), \
                patch.object(hardware.os, 'geteuid', return_value=0), \
                patch.object(hardware, 'check_config_files'), \
                patch.object(hardware, 'write_pair') as write, \
                patch.object(sys.stdin, 'isatty', return_value=True), \
                patch('builtins.input', side_effect=answer), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = hardware.main(['--sensor', 'yes', '--apply'])
            write.assert_not_called()
        return result

    def test_review_cancel_changes_nothing(self):
        self.assertEqual(self.invoke(['c']), 1)
        self.assertEqual(tuple(path.read_bytes() for path in self.paths), self.originals)

    def test_unclear_answer_is_asked_again_without_default(self):
        self.assertEqual(self.invoke(['', 'HARDWARE', 'c']), 1)
        self.assertEqual(tuple(path.read_bytes() for path in self.paths), self.originals)

    def test_one_yes_confirms_existing_wiring_without_rewrite(self):
        self.assertEqual(self.invoke(['y']), 0)
        self.assertEqual(tuple(path.read_bytes() for path in self.paths), self.originals)

    def test_overview_is_grouped_and_readable(self):
        out = io.StringIO()
        with patch.dict(os.environ, {'SONOSCDPLAYER_COLOR': '0'}):
            hardware.show_wiring(PLAYER, INTERFACE, out=lambda line: print(line, file=out))
        text = out.getvalue()
        for heading in ('Display', 'LEDs', 'Buttons', 'Rotary encoder', 'Electrical settings'):
            self.assertIn('\n' + heading + '\n', text)
        self.assertIn('SSD1327 on SPI0, CE0', text)
        self.assertNotIn('{', text)  # no raw TOML tables
        self.assertNotIn('\033[', text)
        with patch.dict(os.environ, {'SONOSCDPLAYER_COLOR': '1'}):
            self.assertIn('\033[', hardware.paint('Display', 'heading'))

    @unittest.skipUnless(os.geteuid() == 0, 'requires root to verify file ownership')
    def test_pair_write_keeps_ownership_and_mode(self):
        proposed = (PLAYER.replace('ssd1327', 'ssd1351').encode(),
                    INTERFACE.replace('power = 17', 'power = 19').encode())
        hardware.write_pair(self.paths, self.originals, proposed)
        self.assertEqual(tuple(path.read_bytes() for path in self.paths), proposed)
        for path in self.paths:
            self.assertEqual(path.stat().st_uid, 0)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    @unittest.skipUnless(os.geteuid() == 0, 'requires root to verify file ownership')
    def test_failed_second_write_restores_both_documents(self):
        from tools import config_swap
        replace = config_swap.replace_atomic
        proposed = tuple(raw + b'\n# changed\n' for raw in self.originals)
        def fail_second(path, data, **kwargs):
            if path == self.paths[1] and data == proposed[1]:
                # Simulate failure after publication, not only before it.
                replace(path, data, **kwargs)
                raise OSError('second write failed')
            return replace(path, data, **kwargs)
        with patch.object(config_swap, 'replace_atomic', side_effect=fail_second):
            with self.assertRaisesRegex(OSError, 'second write failed'):
                hardware.write_pair(self.paths, self.originals, proposed)
        self.assertEqual(tuple(path.read_bytes() for path in self.paths), self.originals)

    @unittest.skipUnless(os.geteuid() == 0, 'requires root to verify file ownership')
    def test_stale_document_refused_before_any_write(self):
        self.paths[1].write_bytes(self.originals[1] + b'\n# concurrent change\n')
        with self.assertRaisesRegex(ValueError, 'changed during review'):
            hardware.write_pair(self.paths, self.originals, (b'new', b'new'))
        self.assertEqual(self.paths[0].read_bytes(), self.originals[0])


class SetupIntegrationTests(unittest.TestCase):
    def test_confirmation_option_refused_in_preview(self):
        result = subprocess.run(['bash', str(ROOT / 'scripts/setup.sh'), '--dry-run',
                                 '--confirm-hardware', '--service-user', 'nobody',
                                 '--packages', 'no', '--spi', 'no', '--i2c', 'no',
                                 '--config', 'no', '--sensor', 'no', '--services', 'no',
                                 '--screens', 'no', '--color', 'never'],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--confirm-hardware requires --apply', result.stderr)

    def test_hardware_review_precedes_hardware_actions(self):
        script = (ROOT / 'scripts/setup.sh').read_text()
        check = script.index('"${hardware[@]}" || fail')
        self.assertLess(script.index('"$ROOT/tools/install_config.py"'), check)
        for command in ('raspi-config nonint do_spi 0', 'raspi-config nonint do_i2c 0',
                        'make -C "$SENSOR_DIR" service', 'sh "$ROOT/tools/build_shutdown_renderer.sh"',
                        '"${install_cmd[@]}"'):
            self.assertLess(check, script.index(command))


if __name__ == '__main__':
    unittest.main()
