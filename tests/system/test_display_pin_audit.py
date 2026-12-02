"""Configuration-only pin auditing for staged display changes."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('display_pin_audit', ROOT / 'tools/display_preflight.py')
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def interface():
    return {
        'buttons': dict(zip(('power', 'connect', 'eject', 'previous', 'stop',
                             'playpause', 'skip', 'volume_up', 'volume_dn'),
                            (17, 21, 20, 15, 18, 14, 16, 27, 22))),
        'encoder': {'encoder_a': 6, 'encoder_b': 26, 'encoder_sw': 5},
    }


def report(inputs, candidate=None, player=None):
    return '\n'.join(audit.preflight_lines(player or {}, inputs, 'ssd1351',
                                           proposed_display=candidate))


def test_staged_pins_are_checked_without_mutating_installed_config():
    player = {'display': {'controller': 'ssd1327', 'dc_pin': 25, 'rst_pin': 24}}
    text = report(interface(), {'dc_pin': 22, 'rst_pin': 5}, player)
    assert 'Current configured controller: ssd1327' in text
    assert 'Proposed DC/RESET: BCM22/BCM5' in text
    assert 'BCM22 overlaps buttons.volume_dn' in text
    assert 'BCM5 overlaps encoder.encoder_sw' in text
    assert 'Pin audit: CONFLICT' in text
    assert player['display'] == {'controller': 'ssd1327', 'dc_pin': 25, 'rst_pin': 24}


@pytest.mark.parametrize('pin, owner', [(2, 'I2C1'), (3, 'I2C1'), (8, 'SPI0'),
                                      (12, 'led_outputs.power_pin'),
                                      (13, 'led_outputs.connection_pin')])
def test_reserved_buses_and_runtime_led_defaults(pin, owner):
    text = report(interface(), {'dc_pin': pin, 'rst_pin': 24})
    assert owner in text
    assert 'Pin audit: CONFLICT' in text


def test_complete_mapping_has_no_known_conflicts():
    assert 'Pin audit: NO KNOWN CONFLICTS' in report(interface())


def test_shift_register_channels_are_not_gpio_pins():
    inputs = interface()
    inputs['shift_registers'] = {'panel': {'type': '74hc165', 'chips': 2,
                                          'load_pin': 4, 'clock_pin': 23, 'data_pin': 19}}
    inputs['buttons'] = {name: f'panel:{n}' for n, name in enumerate(inputs['buttons'])}
    assert 'Pin audit: NO KNOWN CONFLICTS' in report(inputs)
    text = report(inputs, {'dc_pin': 23, 'rst_pin': 24})
    assert 'BCM23 overlaps shift_registers.panel.clock_pin' in text
    assert 'Pin audit: CONFLICT' in text
    inputs['buttons']['power'] = 'panel:16'
    assert 'Pin audit: INCOMPLETE' in report(inputs)


def test_missing_mapping_and_disabled_optional_button():
    assert 'Pin audit: INCOMPLETE' in report(None)
    inputs = interface()
    del inputs['buttons']['power']
    assert 'buttons.power not specified' in report(inputs)
    assert 'Pin audit: INCOMPLETE' in report(inputs)
    for disabled in (-1, '', 'null'):
        inputs = interface()
        inputs['buttons']['speaker_select'] = disabled
        assert 'Pin audit: NO KNOWN CONFLICTS' in report(inputs)


def test_duplicate_gpio_and_unverified_miso_release():
    inputs = interface()
    inputs['buttons']['power'] = 5
    assert 'Pin audit: CONFLICT' in report(inputs)
    inputs = interface()
    inputs['buttons']['power'] = 9
    assert 'Pin audit: INCOMPLETE' in report(inputs)
    assert 'no_miso' in report(inputs)
