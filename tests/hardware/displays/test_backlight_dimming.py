"""Backlight: switched, software PWM or hardware PWM, chosen in [display]."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from sonoscdplayer.hardware.displays.backlight import (
    BacklightConfig, GPIOBacklight, HardwarePWMBacklight, SoftwarePWMBacklight, backlight_for,
    duty_for_brightness, hardware_pwm_overlay, resolve_backlight_control)
from sonoscdplayer.hardware.displays.pins import DisplayPins


def fake_gpio():
    gpio = Mock(BCM=11, OUT=0, IN=1, HIGH=1, LOW=0)
    gpio.gpio_function.return_value = 1
    return gpio


class ChoiceTests(unittest.TestCase):
    def test_brightness_to_duty(self):
        self.assertAlmostEqual(duty_for_brightness(255), 1.0)
        self.assertAlmostEqual(duty_for_brightness(0), 0.03)
        self.assertLess(duty_for_brightness(64), duty_for_brightness(128))
        with self.assertRaises(ValueError):
            duty_for_brightness(256)

    def test_auto_picks_hardware_where_possible(self):
        self.assertEqual(resolve_backlight_control('auto', 18), 'hardware_pwm')
        self.assertEqual(resolve_backlight_control('auto', 9), 'software_pwm')
        self.assertEqual(resolve_backlight_control('switch', 18), 'switch')
        with self.assertRaisesRegex(ValueError, '12, 13, 18 or 19'):
            resolve_backlight_control('hardware_pwm', 9)
        with self.assertRaises(ValueError):
            resolve_backlight_control('dimmer', 9)
        self.assertEqual(hardware_pwm_overlay(19), 'dtoverlay=pwm,pin=19,func=2')
        self.assertEqual(hardware_pwm_overlay(12), 'dtoverlay=pwm,pin=12,func=4')

    def test_backlight_for_each_control(self):
        self.assertIsInstance(backlight_for(9, 'auto'), SoftwarePWMBacklight)
        self.assertIsInstance(backlight_for(18, 'auto'), HardwarePWMBacklight)
        backlight = backlight_for(9, 'switch')
        self.assertIs(type(backlight), GPIOBacklight)

    def test_display_settings(self):
        DisplayPins(controller='st7735s', rotation=90, backlight_pin=19,
                    backlight_control='hardware_pwm')
        with self.assertRaisesRegex(ValueError, '12, 13, 18 or 19'):
            DisplayPins(controller='st7735s', rotation=90, backlight_pin=9,
                        backlight_control='hardware_pwm')
        with self.assertRaisesRegex(ValueError, 'backlight_control'):
            DisplayPins(controller='ssd1351', backlight_control='bright')
        DisplayPins(controller='ssd1351', backlight_control='hardware_pwm')  # no pin: unused


class SoftwarePWMTests(unittest.TestCase):
    def test_dims_switches_and_keeps_light_on_after_exit(self):
        gpio = fake_gpio()
        pwm = gpio.PWM.return_value
        backlight = SoftwarePWMBacklight(BacklightConfig(9, True), gpio=gpio)
        backlight.open()
        gpio.PWM.assert_called_once_with(9, 500)
        pwm.start.assert_called_once_with(0)
        backlight.set_brightness(0)
        backlight.set(True)
        pwm.ChangeDutyCycle.assert_called_with(3.0)
        backlight.set_brightness(255)
        pwm.ChangeDutyCycle.assert_called_with(100.0)
        backlight.set(False)
        pwm.ChangeDutyCycle.assert_called_with(0)
        backlight.release_lit()
        pwm.stop.assert_called_once()
        gpio.output.assert_called_with(9, 1)
        gpio.cleanup.assert_not_called()

    def test_close_switches_off_and_releases(self):
        gpio = fake_gpio()
        backlight = SoftwarePWMBacklight(BacklightConfig(18), gpio=gpio)
        backlight.open()
        backlight.close()
        gpio.PWM.return_value.stop.assert_called_once()
        gpio.cleanup.assert_called_once_with([18])


class HardwarePWMTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.chip = Path(self.folder.name) / 'pwmchip0'
        self.chip.mkdir()
        (self.chip / 'export').write_text('')

    def exported(self, channel):
        path = self.chip / f'pwm{channel}'
        path.mkdir()
        for name in ('period', 'duty_cycle', 'enable'):
            (path / name).write_text('0')
        return path

    def read(self, channel, name):
        return int((self.chip / f'pwm{channel}' / name).read_text())

    def test_exports_channel_and_sets_duty(self):
        channel = self.exported(1)               # BCM19 = channel 1
        backlight = HardwarePWMBacklight(BacklightConfig(19), sysfs=self.folder.name,
                                         sleep=lambda _: None)
        backlight.open()
        self.assertEqual((self.read(1, 'period'), self.read(1, 'enable')), (50000, 1))
        backlight.set(True)
        self.assertEqual(self.read(1, 'duty_cycle'), 50000)
        backlight.set_brightness(0)
        self.assertEqual(self.read(1, 'duty_cycle'), 1500)
        backlight.set(False)
        self.assertEqual(self.read(1, 'duty_cycle'), 0)
        backlight.set(True)
        backlight.release_lit()
        self.assertEqual(self.read(1, 'duty_cycle'), 1500)   # keeps running
        self.assertTrue(channel.is_dir())

    def test_export_is_requested_and_missing_overlay_is_explained(self):
        backlight = HardwarePWMBacklight(BacklightConfig(18), sysfs=self.folder.name,
                                         sleep=lambda _: None)
        with self.assertRaises(OSError):        # export written, but no kernel here
            backlight.open()
        self.assertEqual((self.chip / 'export').read_text(), '0')
        missing = HardwarePWMBacklight(BacklightConfig(18), sysfs=Path(self.folder.name) / 'none')
        with self.assertRaisesRegex(RuntimeError, 'pwm overlay'):
            missing.open()


class BootConfigTests(unittest.TestCase):
    def lines(self, text):
        from tools import boot_config
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'player.toml'
            path.write_text('[display]\ncontroller = "st7735s"\nrotation = 90\n'
                            'dc_pin = 22\nrst_pin = 27\n' + text, encoding='utf-8')
            return boot_config.desired_lines(path)

    def test_overlay_only_for_hardware_pwm(self):
        self.assertIn('dtoverlay=pwm,pin=19,func=2', self.lines('backlight_pin = 19\n'))
        self.assertFalse([l for l in self.lines('backlight_pin = 19\nbacklight_control = "software_pwm"\n')
                          if 'pwm' in l])
        lines = self.lines('backlight_pin = 9\n')
        self.assertIn('dtoverlay=spi0-1cs,no_miso', lines)
        self.assertFalse([l for l in lines if l.startswith('dtoverlay=pwm')])

    def test_another_pwm_overlay_is_a_conflict(self):
        from tools import boot_config
        lines = self.lines('backlight_pin = 19\n')
        with self.assertRaises(boot_config.ConflictError):
            boot_config.update('dtoverlay=pwm-2chan\n', lines)
        self.assertEqual(boot_config.update('dtoverlay=pwm,pin=19,func=2\n', lines).count('pwm,pin=19'), 1)


if __name__ == '__main__':
    unittest.main()
