#!/usr/bin/env python3
"""Resolve build-time display selection from the same TOML as the live service."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from sonoscdplayer.hardware.displays.pins import load_display_pins
from sonoscdplayer.hardware.displays.runtime import backend_for


def render_header(config):
    return ('/* Generated from [display]; do not edit. */\n'
            '#ifndef SONOSCDPLAYER_DISPLAY_CONFIG_H\n'
            '#define SONOSCDPLAYER_DISPLAY_CONFIG_H\n'
            f'#define SONOSCDPLAYER_OLED_SPI_BUS {config.spi_bus}u\n'
            f'#define SONOSCDPLAYER_OLED_SPI_DEVICE {config.spi_device}u\n'
            f'#define SONOSCDPLAYER_OLED_DC_PIN {config.dc_pin}u\n'
            f'#define SONOSCDPLAYER_OLED_RST_PIN {config.rst_pin}u\n'
            f'#define SONOSCDPLAYER_DISPLAY_SPI_HZ {config.spi_hz}u\n'
            f'#define SONOSCDPLAYER_DISPLAY_CONTROLLER "{config.controller}"\n'
            f'#define SONOSCDPLAYER_DISPLAY_I2C_BUS {config.i2c_bus}u\n'
            f'#define SONOSCDPLAYER_DISPLAY_I2C_ADDRESS 0x{config.i2c_address:02x}u\n'
            '#endif\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--boot-splash', action='store_true',
                        help='print yes or no: a firmware boot splash exists for the controller')
    parser.add_argument('--shutdown-screens', action='store_true',
                        help='print yes or no: shutdown screen programs exist for the controller')
    args = parser.parse_args(argv)
    config = load_display_pins(args.config)
    if args.boot_splash or args.shutdown_screens:
        backend = backend_for(config.controller)
        print('yes' if (backend.boot_splash if args.boot_splash else backend.shutdown_screens)
              else 'no')
        return
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(render_header(config), encoding='ascii')
    print(backend_for(config.controller).controller)


if __name__ == '__main__':
    main()
