"""Character LCDs (HD44780 16x2 and 20x4 on a PCF8574 I2C backpack)."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

from sonoscdplayer.hardware.displays.hd44780 import (
    BACKLIGHT, CUSTOM_CHARACTERS, DISPLAY_GLYPHS, ENABLE, HD44780, REGISTER_SELECT,
    DisplayConfig, custom_character_bytes, encode_row)
from sonoscdplayer.hardware.displays.pins import DisplayPins, load_display_pins
from sonoscdplayer.hardware.displays.runtime import backend_for
from sonoscdplayer.ui.displays.backend import CharacterFrame
from sonoscdplayer.ui.renderers.character_lcd import (CharacterRenderer, character_frame_image,
                                                      left_and_right, scrolling_window)
from sonoscdplayer.ui.screens.semantic_screen import ScreenItem, SemanticScreen
from sonoscdplayer.ui.screens.semantic_views import (navigation_screen, system_screen,
                                                     volume_screen)

ROOT = Path(__file__).resolve().parents[2]
LCD16 = DisplayPins(controller='hd44780_16x2')
LCD20 = DisplayPins(controller='hd44780_20x4', i2c_address=0x3F)


class RecordingDevice:
    def __init__(self):
        self.writes = []
        self.opened = False

    def open(self):
        self.opened = True

    def write(self, data):
        self.writes.append(bytes(data))

    def close(self):
        self.opened = False


def decoded(writes):
    """(register_select, byte) pairs from the clocked expander writes."""
    nibbles = []
    for chunk in writes:
        for index in range(0, len(chunk) - 2, 3):
            high = chunk[index]
            if high & ENABLE and chunk[index + 1] == high & ~ENABLE & 0xFF:
                nibbles.append((high & REGISTER_SELECT, high >> 4))
    return [(nibbles[i][0], (nibbles[i][1] << 4) | nibbles[i + 1][1])
            for i in range(0, len(nibbles) - 1, 2)]


def playback(state='playing', *, title='Schrei nach Liebe', artist='Die Ärzte'):
    items = [ScreenItem('album', 'album', value='Example'),
             ScreenItem('artist', 'artist', value=artist),
             ScreenItem('track_title', 'title', value=title),
             ScreenItem('track', 'track', value='3/12'),
             ScreenItem('speaker', 'speaker', value='Living Room'),
             ScreenItem('playback', 'playback', value=state)]
    if state != 'stopped':
        items += [ScreenItem('elapsed_seconds', 'e', value='83'),
                  ScreenItem('duration_seconds', 'd', value='245')]
    return SemanticScreen('playback', items=tuple(items))


class ConfigurationTests(unittest.TestCase):
    def test_controllers_are_i2c_text_displays(self):
        for controller, layout in (('hd44780_16x2', 'character_16x2'),
                                   ('hd44780_20x4', 'character_20x4')):
            spec = backend_for(controller)
            self.assertEqual((spec.layout, spec.interface, spec.boot_splash,
                              spec.shutdown_screens), (layout, 'i2c', False, True))
        self.assertEqual(LCD16.interface, 'i2c')
        self.assertEqual(DisplayPins().interface, 'spi')
        with self.assertRaisesRegex(ValueError, 'interface'):
            DisplayPins(controller='hd44780_16x2', interface='spi')
        with self.assertRaisesRegex(ValueError, 'i2c_address'):
            DisplayPins(controller='hd44780_16x2', i2c_address=0x80)

    def test_toml_takes_a_hexadecimal_address(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'player.toml'
            config.write_text('[display]\ncontroller = "hd44780_20x4"\ni2c_address = 0x3F\n',
                              encoding='utf-8')
            self.assertEqual(load_display_pins(config).i2c_address, 0x3F)

    def test_configure_and_preflight(self):
        from tools import configure
        from tools.display_preflight import preflight_lines
        answers = iter(['0x3f'])
        self.assertEqual(configure.ask('I2C address', 0x27, 0x27, 'int', bounds=(3, 0x77),
                                       read=lambda _: next(answers), out=print), 0x3F)
        lines = preflight_lines({'display': {}}, None, 'hd44780_16x2',
                                proposed_display={'i2c_address': 0x27})
        text = '\n'.join(lines)
        self.assertIn('I2C1 address: 0x27', text)
        self.assertNotIn('DC/RESET', text)
        conflict = preflight_lines({'display': {}}, None, 'hd44780_16x2',
                                   proposed_display={'i2c_address': 0x52})
        self.assertIn('light sensor', '\n'.join(conflict))

    def test_boot_config_writes_no_reset_line_for_i2c(self):
        from tools import boot_config
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'player.toml'
            config.write_text('[display]\ncontroller = "hd44780_16x2"\nrst_pin = 27\n',
                              encoding='utf-8')
            lines = boot_config.desired_lines(config)
        self.assertNotIn('gpio=27=op,dh', lines)


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.device = RecordingDevice()
        self.lcd = HD44780(self.device, DisplayConfig(columns=16, rows=2), sleep=lambda _: None)

    def test_open_sets_4bit_mode_and_loads_the_own_characters(self):
        self.lcd.open()
        commands = decoded(self.device.writes)
        self.assertIn((0, 0x28), commands)          # 4 bits, two lines
        self.assertIn((0, 0x40), commands)          # CGRAM address 0
        data = bytes(value for register, value in commands if register)
        self.assertEqual(data, custom_character_bytes())
        self.assertEqual(commands[-1], (0, 0x0C))   # display on, no cursor
        self.assertTrue(all(chunk[0] & BACKLIGHT for chunk in self.device.writes))

    def test_show_writes_only_changed_rows(self):
        self.lcd.open()
        self.device.writes.clear()
        self.lcd.show(CharacterFrame(('Lautstärke    35', '█' * 6 + ' ' * 10)))
        written = decoded(self.device.writes)
        self.assertIn((0, 0x80), written)
        self.assertIn((0, 0xC0), written)
        text = bytes(value for register, value in written if register)
        self.assertEqual(text[:16], encode_row('Lautstärke    35'))
        self.device.writes.clear()
        self.lcd.show(CharacterFrame(('Lautstärke    40', '█' * 6 + ' ' * 10)))
        self.assertEqual([command for register, command in decoded(self.device.writes)
                          if not register], [0x80])
        with self.assertRaises(ValueError):
            self.lcd.show(CharacterFrame(('too short', '')))

    def test_codes_use_cgram_and_both_roms(self):
        slots = {character: slot for slot, (character, _) in enumerate(CUSTOM_CHARACTERS)}
        self.assertEqual(encode_row('▶⏸■äöüÄÖÜ'),
                         bytes([slots['▶'], slots['⏸'], 0xFF, slots['ä'], slots['ö'],
                                slots['ü'], slots['Ä'], slots['Ö'], slots['Ü']]))
        self.assertEqual(encode_row('a\\b~ß'), b'a/b-?')
        self.assertEqual(len(custom_character_bytes()), 64)

    def test_light_standby_and_close(self):
        self.lcd.open()
        self.lcd.set_contrast(0)
        self.assertFalse(self.device.writes[-1][0] & BACKLIGHT)
        self.lcd.set_contrast(10)
        self.assertTrue(self.device.writes[-1][0] & BACKLIGHT)
        self.lcd.set_display(False)
        self.assertEqual(decoded(self.device.writes[-1:]), [(0, 0x08)])
        self.lcd.close(blank=False)
        self.assertFalse(self.device.opened)
        self.lcd.open()
        self.device.writes.clear()
        self.lcd.close()
        self.assertIn((0, 0x01), decoded(self.device.writes))


class RendererTests(unittest.TestCase):
    def setUp(self):
        self.lcd16 = CharacterRenderer(16, 2, glyphs=DISPLAY_GLYPHS, language='de')
        self.lcd20 = CharacterRenderer(20, 4, glyphs=DISPLAY_GLYPHS, language='de')

    def test_player_status(self):
        frame = self.lcd16.render(playback(), elapsed=0)
        self.assertEqual(frame.lines[0], '▶ 03/12     1:23')
        self.assertTrue(frame.lines[1].startswith('Schrei nach Lieb'))
        frame = self.lcd20.render(playback('paused'), elapsed=0)
        self.assertEqual(frame.lines[0], '⏸ 03/12    1:23/4:05')
        self.assertEqual(frame.lines[2].rstrip(), 'Die Ärzte')
        self.assertEqual(frame.lines[3].rstrip(), 'Living Room')
        stopped = self.lcd16.render(playback('stopped'), elapsed=0)
        self.assertEqual(stopped.lines[0].rstrip(), '■ 03/12')

    def test_long_texts_scroll_after_a_pause(self):
        self.assertEqual(scrolling_window('short', 8, 50), 'short   ')
        self.assertEqual(scrolling_window('abcdefghijkl', 8, 0), 'abcdefgh')
        self.assertEqual(scrolling_window('abcdefghijkl', 8, 2.0 + 1 / 3 + .01), 'bcdefghi')
        self.assertEqual(left_and_right('▶ 03/12', '1:23', 16), '▶ 03/12     1:23')

    def test_without_own_characters_plain_ascii_is_used(self):
        plain = CharacterRenderer(16, 2, language='de')
        frame = plain.render(playback(), elapsed=0)
        self.assertEqual(frame.lines[0], '> 03/12     1:23')
        self.assertIn('Aerzte', plain.render(playback(title='x' * 3), elapsed=0).lines[1])

    def test_menus_volume_and_system_texts(self):
        menu = self.lcd20.render(navigation_screen('main', 1, language='de'), elapsed=0)
        self.assertEqual(menu.lines[0].rstrip(), 'Hauptmenü')
        self.assertTrue(menu.lines[2].startswith('> '))
        volume = self.lcd16.render(volume_screen(50, language='de'), elapsed=0)
        self.assertEqual(volume.lines, ('Lautstärke    50', '█' * 8 + ' ' * 8))
        safe = self.lcd20.render(system_screen('safe', language='de'), elapsed=0)
        self.assertEqual([line.strip() for line in safe.lines],
                         ['', 'Kann jetzt', 'ausgeschaltet werden', ''])
        start = self.lcd16.render(system_screen('start', language='de'), elapsed=0)
        self.assertEqual(start.lines[0].strip(), 'Wird gestartet')

    def test_frame_picture_for_snapshots(self):
        from sonoscdplayer.hardware.displays.frames import frame_to_image
        image = frame_to_image(self.lcd16.render(playback(), elapsed=0))
        self.assertGreater(image.width, image.height)
        self.assertEqual(character_frame_image(CharacterFrame(('ab', 'cd'))).mode, 'RGB')


class DisplayServiceTests(unittest.TestCase):
    def test_frames_for_status_notice_menu_and_start(self):
        from sonoscdplayer.ui.display_service import semantic_start_frame
        from sonoscdplayer.ui.displays.semantic_frames import semantic_display_frames
        from sonoscdplayer.ui.menu.interactive_menu import InteractiveMenu
        for pins, columns, rows in ((LCD16, 16, 2), (LCD20, 20, 4)):
            with self.subTest(controller=pins.controller):
                frames = semantic_display_frames(pins, backend_for(pins.controller))
                self.assertTrue(frames.text_only)
                status = {'state': 'STOPPED', 'disc_present': False}
                frame = frames.status_frame(status, language='de')
                self.assertEqual((len(frame.lines), len(frame.lines[0])), (rows, columns))
                notice = frames.notice_frame('status.player_offline', language='de')
                self.assertIsInstance(notice, CharacterFrame)
                menu = InteractiveMenu()
                menu.active = True
                self.assertIsInstance(frames.menu_frame(menu), CharacterFrame)
                start = semantic_start_frame(frames, '/nonexistent.png', 'de', pins)
                self.assertIn('Wird gestartet', ''.join(start.lines))
                switch = frames.display_switch_frame('en')
                self.assertIsInstance(switch, CharacterFrame)
                self.assertEqual(frames.image_frame(None), frames.last_frame or start)

    def test_display_loop_compares_text_frames(self):
        from sonoscdplayer.ui.display_service import frame_content
        self.assertEqual(frame_content(CharacterFrame(('a', 'b'))), ('a', 'b'))


class ShutdownFrameTests(unittest.TestCase):
    def test_geometry_and_bytes(self):
        from sonoscdplayer.ui.displays.system_screen_frames import (character_system_frame_bytes,
                                                                    frame_geometry)
        self.assertEqual(frame_geometry(LCD16), (16, 2, 64 + 32, 'hd44780-text'))
        self.assertEqual(frame_geometry(LCD20), (20, 4, 64 + 80, 'hd44780-text'))
        for name in ('wait', 'transition', 'reboot', 'final'):
            for language in ('de', 'en'):
                data = character_system_frame_bytes(name, language, LCD16)
                self.assertEqual(len(data), 96)
                self.assertEqual(data[:64], custom_character_bytes())
        # "Wird heruntergefahren..." leaves out the ellipsis to fit 16 columns.
        text = character_system_frame_bytes('wait', 'de', LCD16)[64:]
        self.assertEqual(text, encode_row('      Wird      ' + 'heruntergefahren'))

    @unittest.skipUnless(shutil.which('cc'), 'C compiler needed')
    def test_shutdown_programs_build(self):
        for controller, expected in (('hd44780_16x2', '16x2 format=hd44780-text size=96'),
                                     ('hd44780_20x4', '20x4 format=hd44780-text size=144')):
            with tempfile.TemporaryDirectory() as folder:
                config = Path(folder) / 'player.toml'
                config.write_text(f'[display]\ncontroller = "{controller}"\n'
                                  'i2c_address = 0x3F\n', encoding='utf-8')
                for script, text in (('build_shutdown_renderer.sh', expected),
                                     ('build_final_shutdown_hook.sh', 'action=poweroff')):
                    result = subprocess.run(
                        ['sh', str(ROOT / 'tools' / script)], capture_output=True, text=True,
                        env=os.environ | {
                            'BUILD_DIR': str(Path(folder) / script),
                            'DISPLAY_CONFIG': str(config),
                            'SONOSCDPLAYER_CONFIG_DIR': str(Path(folder) / 'none'),
                            'SONOSCDPLAYER_STATE_DIR': str(Path(folder) / 'state')})
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn(text, result.stdout)
                header = (Path(folder) / 'build_shutdown_renderer.sh' / 'display_config.h')
                self.assertIn('SONOSCDPLAYER_DISPLAY_I2C_ADDRESS 0x3fu', header.read_text())


if __name__ == '__main__':
    unittest.main()


class AboutTests(unittest.TestCase):
    def test_label_above_value_and_turning(self):
        from sonoscdplayer.ui.screens.semantic_views import about_screen
        facts = {'system': {'model': 'Raspberry Pi 4 Model B Rev 1.5', 'temperature': 51.6,
                            'throttled': 0},
                 'network': {'addresses': [('eth0', '10.0.0.20')]},
                 'software': {'version': '0.10.0', 'commit': 'abc1234',
                              'services': {'sonoscdplayer-player.service': 'active'}},
                 'drive': {'name': 'ASUS SDRW-08U1MT'}}
        lcd = CharacterRenderer(16, 2, glyphs=DISPLAY_GLYPHS, language='en')
        screen = about_screen(facts, 0, language='en')
        self.assertEqual(lcd.render(screen, elapsed=0).lines,
                         ('Version         ', ' 0.10.0 (abc1234'))
        self.assertEqual(lcd.render(screen, elapsed=3).lines[0].rstrip(), 'IP addresses')
        big = CharacterRenderer(20, 4, glyphs=DISPLAY_GLYPHS, language='en')
        page2 = big.render(about_screen(facts, 1, language='en'), elapsed=0).lines
        self.assertEqual(page2[3].rstrip(), ' 52 C - ok')
