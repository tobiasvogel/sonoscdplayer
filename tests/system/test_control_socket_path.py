"""Every program that talks to the player uses the same control socket by default."""
import argparse
from pathlib import Path
import re
import unittest
from unittest import mock

from sonoscdplayer.system import config_paths

ROOT = Path(__file__).resolve().parents[2]
INSTALLED_SOCKET = '/run/sonoscdplayer/control.sock'


def socket_default_of(main_function, *, required_arguments=()):
    """The --socket default a command line would use, without running the program."""
    captured = {}

    def stop_after_parsing(parser, *_args, **_kwargs):
        captured['socket'] = parser.get_default('socket')
        raise SystemExit(0)

    with mock.patch.object(argparse.ArgumentParser, 'parse_args', stop_after_parsing):
        try:
            main_function(list(required_arguments))
        except SystemExit:
            pass
    return captured.get('socket')


class ControlSocketPathTests(unittest.TestCase):
    def test_constant_is_the_path_the_installed_units_use(self):
        self.assertEqual(config_paths.PLAYER_CONTROL_SOCKET, INSTALLED_SOCKET)
        unit = (ROOT / 'systemd' / 'sonoscdplayer-player.service').read_text(encoding='utf-8')
        self.assertIn(f'--socket {INSTALLED_SOCKET}', unit)

    def test_command_line_defaults_use_the_constant(self):
        from sonoscdplayer.player import remote, service
        from sonoscdplayer.hardware.leds import led_service
        from sonoscdplayer.web import server
        from sonoscdplayer.ui import display_service
        for name, main_function in (('player.remote', remote.run),
                                    ('player.service', service.run),
                                    ('led_service', led_service.main),
                                    ('web.server', server.run),
                                    ('display_service', display_service.main)):
            with self.subTest(program=name):
                self.assertEqual(socket_default_of(main_function), INSTALLED_SOCKET)

    def test_module_defaults_use_the_constant(self):
        from sonoscdplayer.hardware.inputs import button_service
        from sonoscdplayer.ui.menu import player_adapter
        from sonoscdplayer.ui.menu.speakers import target_rpc_client
        import inspect
        self.assertEqual(button_service.DEFAULT_SOCKET, INSTALLED_SOCKET)
        self.assertEqual(target_rpc_client.DEFAULT_SOCKET, INSTALLED_SOCKET)
        self.assertEqual(inspect.signature(player_adapter.read_status).parameters['path'].default,
                         INSTALLED_SOCKET)

    def test_standalone_config_swap_tool_names_the_same_path(self):
        text = (ROOT / 'tools' / 'config_swap.py').read_text(encoding='utf-8')
        self.assertRegex(text, re.escape(f"DEFAULT_SOCKET = '{INSTALLED_SOCKET}'"))

    def test_no_program_falls_back_to_the_old_temporary_path(self):
        old_path = '/tmp/' + 'sonoscdplayer-control.sock'
        for path in list((ROOT / 'src').rglob('*.py')) + list((ROOT / 'tools').glob('*.py')):
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.assertNotIn(old_path, path.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
