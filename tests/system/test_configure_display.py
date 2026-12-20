"""Offline display wizard preview and runtime validation."""
import importlib.util
from pathlib import Path
import tomllib
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('display_wizard', ROOT / 'tools/configure.py')
wizard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wizard)


def test_preview_fields_match_runtime_catalogue():
    original = wizard.display_values({})
    keys = [key for _, group in wizard.DISPLAY_GROUPS for key in group]
    assert len(keys) == len(set(keys))
    assert set(keys) == set(original) - {'interface', 'spi_bus', 'spi_device'}


def test_switch_preserves_wiring_and_stages_review():
    parsed = {'streaming': {'max_buffer_mib': 16}, 'display': {'dc_pin': 22, 'rst_pin': 27}}
    current = wizard.existing_values(parsed, tomllib.loads(wizard.REFERENCE.read_text()))
    answers = iter(['4', '1', 'ssd1351', '3', '90', 'bgr', '0', '11', 'y'])
    output = []
    changes = wizard.interactive_choices(current, 100, parsed=parsed,
                                         read=lambda _: next(answers), out=output.append)
    assert changes == {('display', 'controller'): 'ssd1351',
                       ('display', 'rotation'): 90, ('display', 'color_order'): 'bgr'}
    assert any('display.controller:' in line for line in output)
    assert any('Pin audit: INCOMPLETE' in line for line in output)
    assert parsed['display'] == {'dc_pin': 22, 'rst_pin': 27}


def test_invalid_pin_combination_keeps_previous_candidate():
    original = wizard.display_values({})
    answers = iter(['2', '8', '24', '', '', '0'])
    output = []
    assert wizard.display_preview({}, original, read=lambda _: next(answers),
                                  out=output.append) == original
    assert any('conflict' in line for line in output)


def test_switch_to_grayscale_requires_explicit_confirmation():
    parsed = {'display': {'controller': 'ssd1351', 'rotation': 90, 'color_order': 'bgr'}}
    original = wizard.display_values(parsed)
    answers = iter(['1', 'ssd1327', 'n', '1', 'ssd1327', 'y', '0'])
    result = wizard.display_preview(parsed, original, read=lambda _: next(answers), out=lambda _: None)
    assert result['controller'] == 'ssd1327'
    assert result['rotation'] == 0 and result['color_order'] == 'rgb'


@pytest.mark.parametrize('apply', [False, True])
def test_main_never_writes_display_preview(tmp_path, apply):
    player = tmp_path / 'player.toml'
    original = '[streaming]\nmax_buffer_mib = 16\n'
    player.write_text(original)
    args = ['--config', str(player)] + (['--apply'] if apply else [])
    with (patch.object(wizard.sys.stdin, 'isatty', return_value=True),
          patch.object(wizard.os, 'geteuid', return_value=0),
          patch.object(wizard, 'interactive_choices', return_value={('display', 'controller'): 'ssd1351'}),
          patch.object(wizard, 'load_swap', side_effect=AssertionError('must not swap'))):
        assert wizard.main(args) == int(apply)
    assert player.read_text() == original


def test_display_switch_accepts_keys_missing_from_player_toml(tmp_path):
    """The switch compares with the present [display] values, defaults included.

    An older player.toml has no backlight_pin; switching to a display that
    needs one used to stop with "unknown configuration change".
    """
    player = tmp_path / 'player.toml'
    player.write_text('[streaming]\nmax_buffer_mib = 16\n\n[display]\ncontroller = "ssd1351"\n'
                      'rotation = 90\n', encoding='utf-8')
    interface = tmp_path / 'interface.toml'
    interface.write_text((ROOT / 'config/interface.example.toml').read_text(), encoding='utf-8')
    changes = {('display', 'controller'): 'gc9a01', ('display', 'backlight_pin'): 9}
    seen = {}

    def switch(path, updated, **_):
        seen['display'] = tomllib.loads(updated.decode('utf-8'))['display']
        return 0
    with (patch.object(wizard.sys.stdin, 'isatty', return_value=True),
          patch.object(wizard.os, 'geteuid', return_value=0),
          patch.object(wizard, 'interactive_choices', return_value=changes),
          patch('tools.display_switch.switch', side_effect=switch)):
        assert wizard.main(['--config', str(player), '--interface-config', str(interface),
                            '--apply', '--display-switch']) == 0
    assert seen['display']['controller'] == 'gc9a01'
    assert seen['display']['backlight_pin'] == 9
    assert seen['display']['rotation'] == 90
