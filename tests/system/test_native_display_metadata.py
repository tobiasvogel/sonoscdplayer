"""Pure, offline checks of the native swap metadata protocol."""
from types import SimpleNamespace

import pytest

from tools.native_display_metadata import matches_swap_metadata


@pytest.fixture(params=[False, True])
def record(request):
    color = request.param
    controller = 'ssd1351' if color else 'ssd1327'
    config = SimpleNamespace(controller=controller, interface='spi', spi_bus=0,
                             spi_device=0, dc_pin=22, rst_pin=27, spi_hz=4000000,
                             rotation=90 if color else 0,
                             color_order='bgr' if color else 'rgb')
    spec = SimpleNamespace(controller=controller, color=color,
                           pixel_format='rgb565' if color else 'gray4-packed')
    output = (f'phase=swap_wait language=de backend={controller} 128x128 '
              f'format={spec.pixel_format} size={32768 if color else 8192} '
              'config_version=1 interface=spi spi_bus=0 spi_device=0 '
              'dc_pin=22 rst_pin=27 spi_hz=4000000 '
              f'rotation={config.rotation} color_order={config.color_order}\n')
    return output, config, spec


def test_matching_record(record):
    output, config, spec = record
    assert matches_swap_metadata(output, config, spec)
    assert matches_swap_metadata(output.replace('language=de', 'language=en'), config, spec)


@pytest.mark.parametrize('field', ['phase', 'backend', 'format', 'size', 'language',
                                  'config_version', 'interface', 'spi_bus', 'spi_device',
                                  'dc_pin', 'rst_pin', 'spi_hz', 'rotation', 'color_order'])
def test_missing_or_duplicate_field_rejected(record, field):
    output, config, spec = record
    token = next(token for token in output.split() if token.startswith(field + '='))
    assert not matches_swap_metadata(output.replace(token, ''), config, spec)
    assert not matches_swap_metadata(output.strip() + ' ' + token, config, spec)


@pytest.mark.parametrize('field,value', [('dc_pin', 25), ('rst_pin', 24), ('spi_hz', 2000000),
                                        ('spi_bus', 1), ('spi_device', 1),
                                        ('rotation', 180), ('interface', 'i2c'),
                                        ('color_order', 'unknown'), ('controller', 'unknown')])
def test_different_confirmed_config_rejected(record, field, value):
    output, config, spec = record
    setattr(config, field, value)
    assert not matches_swap_metadata(output, config, spec)


@pytest.mark.parametrize('suffix', [' 128x128', ' unexpected=1', '\nextra', ' noise', 'x' * 1025])
def test_ambiguous_or_oversized_output_rejected(record, suffix):
    output, config, spec = record
    assert not matches_swap_metadata(output.strip() + suffix, config, spec)
