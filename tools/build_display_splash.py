#!/usr/bin/env python3
"""Generate firmware splash commands for the configured display backend."""
import argparse
from pathlib import Path
import sys
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))
from sonoscdplayer.hardware.displays.pins import DisplayPins, load_display_pins
from sonoscdplayer.hardware.displays.frames import image_to_frame
from sonoscdplayer.hardware.displays.runtime import backend_for


def frame_bytes(image, config):
    """``image`` as native panel bytes for the configured controller."""
    from sonoscdplayer.ui.displays.system_screen_frames import native_frame_bytes
    return native_frame_bytes(image, config)


def sh1107_splash_lines(frame, config, *, chunk):
    """SH1107: every command byte on its own line (its parameters need DC LOW)."""
    from sonoscdplayer.hardware.displays.sh1107 import DisplayConfig
    offset = DisplayConfig().display_offset
    init = ((0xae,), (0x20,), (0xa0,), (0xc0,), (0xa8, 0x7f), (0xd3, offset), (0xdc, 0x00),
            (0xd5, 0x50), (0xd9, 0x22), (0xdb, 0x35), (0xad, 0x81),
            (0x81, config.contrast), (0xa4,), (0xa6,))
    lines = [f'# sh1107 SPI0/CE0; RST{config.rst_pin} must already be HIGH',
             f'define oled spi [copi 10] [cipo 9] [sclk 11] [cs 8] [dc {config.dc_pin}] [freq {config.spi_hz}]']
    for command in init:
        lines.extend(f'oled 0x{value:02x}' for value in command)
    for page in range(16):
        lines += [f'oled 0x{0xb0 | page:02x}', 'oled 0x00', 'oled 0x10']
        data = frame[page * 64:(page + 1) * 64]
        for start in range(0, len(data), chunk):
            lines.append('oled [DATA_ONLY] ' + ' '.join(f'0x{v:02x}' for v in data[start:start + chunk]))
    lines.append('oled 0xaf')
    return '\n'.join(lines) + '\n'


def build(image, config=DisplayPins(), *, chunk=128):
    frame = frame_bytes(image, config)
    if not backend_for(config.controller).boot_splash:
        raise ValueError(f'no firmware boot splash for {config.controller} yet')
    if config.controller == 'sh1107':
        if type(chunk) is not int or not 1 <= chunk <= 4096:
            raise ValueError('invalid splash chunk size')
        return sh1107_splash_lines(frame, config, chunk=chunk)
    if config.controller == 'ssd1327':
        from tools.build_ssd1327_splash import build as legacy_build
        return legacy_build(frame, hz=config.spi_hz, contrast=config.contrast,
                            chunk=chunk, pins=config)
    if type(chunk) is not int or not 1 <= chunk <= 4096:
        raise ValueError('invalid splash chunk size')
    from sonoscdplayer.hardware.displays.ssd1351 import DisplayConfig, initialization_commands
    from sonoscdplayer.hardware.displays.ssd1351_backend import master_current
    native = DisplayConfig(color_order=config.color_order,
                           brightness=master_current(config.contrast))
    lines = [f'# {config.controller} SPI0/CE0; RST{config.rst_pin} must already be HIGH',
             f'define oled spi [copi 10] [cipo 9] [sclk 11] [cs 8] [dc {config.dc_pin}] [freq {config.spi_hz}]']
    # SplashAsm's first byte uses DC LOW, remaining bytes DC HIGH.
    for command, params in initialization_commands(native):
        lines.append('oled ' + ' '.join(f'0x{v:02x}' for v in bytes([command])+params))
    lines += ['oled 0x15 0x00 0x7f', 'oled 0x75 0x00 0x7f', 'oled 0x5c']
    for offset in range(0, len(frame), chunk):
        lines.append('oled [DATA_ONLY] ' + ' '.join(f'0x{v:02x}' for v in frame[offset:offset+chunk]))
    lines.append('oled 0xaf')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('png', nargs='?', type=Path)
    parser.add_argument('--display-config', type=Path)
    parser.add_argument('-o', '--output', type=Path, required=True)
    args = parser.parse_args(argv)
    from sonoscdplayer.system.config_paths import player_config
    config = load_display_pins(args.display_config or player_config())
    if args.png:
        with Image.open(args.png) as source:
            source.load()
            image = source.copy()
    else:
        from sonoscdplayer.ui.system_screens import screen_image
        from sonoscdplayer.ui.config import load_ui_config
        from sonoscdplayer.ui.i18n import available_languages
        from sonoscdplayer.ui.language_state import UiState
        language = (UiState(log=lambda _: None).language(available_languages())
                    or load_ui_config().language)
        from sonoscdplayer.ui.displays.system_screen_frames import system_screen_image
        image = system_screen_image('start', language, config)
    args.output.write_text(build(image, config), encoding='ascii')
    print(f'Wrote {args.output}: {config.controller}')


if __name__ == '__main__':
    main()
