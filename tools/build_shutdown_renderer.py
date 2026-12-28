#!/usr/bin/env python3
"""Build-only frame generation for the selected shutdown display backend.

The late-shutdown executable does not need Python, Pillow, or filesystem images.
Each frame combines the icon from the artwork PNG (upper part) with the
localized status text, rendered here at build time in the UI language from
ui.toml. Changing the language therefore requires rebuilding the shutdown
programs. Layout and font live in src/sonoscdplayer/ui/system_screens.py (shared with the OLED
start screen); the C programs need neither Python nor the font.
"""
import argparse
import re
from pathlib import Path
import sys
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))
from sonoscdplayer.ui import system_screens as system_screen  # noqa: E402
from sonoscdplayer.ui.system_screens import (  # noqa: E402,F401  (re-exported for tests)
    ICON_BOTTOM, TEXT_FONT, TEXT_MARGIN, layout_text)

FRAME_NAMES = ('wait', 'transition', 'reboot', 'final', 'safe')


def _pack(image: Image.Image) -> bytes:
    gray_bytes = image.tobytes()
    return bytes((((gray_bytes[i] * 15 + 127) // 255) << 4) |
                 ((gray_bytes[i + 1] * 15 + 127) // 255)
                 for i in range(0, len(gray_bytes), 2))


def compose_frame(artwork: Path, text: str) -> bytes:
    """Icon from the artwork PNG plus centered localized text, packed."""
    return _pack(system_screen.compose_image(artwork, text))


def frame_text(name: str, language: str) -> str:
    return system_screen.screen_text(name, language)


def configured_language() -> str:
    from sonoscdplayer.ui.config import load_ui_config
    return load_ui_config().language


def pack_ssd1327(path: Path) -> bytes:
    with Image.open(path) as source:
        source.load()
        if not 0 < source.width <= 4096 or not 0 < source.height <= 4096:
            raise ValueError('invalid source image dimensions')
        rgba = source.convert('RGBA')
    backdrop = Image.new('RGBA', rgba.size, (0, 0, 0, 255))
    mono = Image.alpha_composite(backdrop, rgba).convert('L')
    fitted = ImageOps.contain(mono, (128, 128), method=Image.Resampling.LANCZOS)
    canvas = Image.new('L', (128, 128), 0)
    canvas.paste(fitted, ((128 - fitted.width) // 2, (128 - fitted.height) // 2))
    return _pack(canvas)


def c_identifier(language: str) -> str:
    return re.sub(r'[^A-Za-z0-9]', '_', language)


def generate(wait: Path, final: Path, reboot: Path, transition: Path, output: Path,
             backend: str, language: str | None = None, display_config=None, *,
             safe_to_unplug: Path | None = None) -> None:
    """Write frames for every installed locale file plus a language table.

    The C programs pick the set at runtime from the UI state file and fall
    back to the default language (ui.toml, or --language). A new language is
    picked up just by adding its locale file; nothing else lists languages.

    ``safe_to_unplug`` is the artwork of the last power-off frame ("safe to
    unplug now"); without it the bundled safetounplug_screen.png is used.
    """
    from sonoscdplayer.hardware.displays.pins import DisplayPins
    from sonoscdplayer.hardware.displays.runtime import backend_for
    config = display_config or DisplayPins(controller=backend)
    backend_for(config.controller)  # rejects an unregistered controller
    if backend != config.controller:
        raise ValueError('backend does not match display configuration')
    from sonoscdplayer.ui.displays.system_screen_frames import (character_system_frame_bytes,
                                                                frame_geometry,
                                                                native_frame_bytes,
                                                                system_screen_image)
    width, height, byte_count, pixel_format = frame_geometry(config)

    from sonoscdplayer.ui.i18n import available_languages
    languages = available_languages()
    default = language if language is not None else configured_language()
    if default not in languages:
        raise ValueError('default language has no locale file: ' + default)
    if safe_to_unplug is None:
        safe_to_unplug = (ROOT / 'src/sonoscdplayer/assets/screens'
                          / system_screen.SCREENS['safe'][0])
    sources = {'wait': wait, 'final': final, 'reboot': reboot, 'transition': transition,
               'safe': safe_to_unplug}
    identifiers = {}
    for lang in languages:
        ident = c_identifier(lang)
        if ident in identifiers.values():
            raise ValueError('locale names collide in C: ' + lang)
        identifiers[lang] = ident
    output.parent.mkdir(parents=True, exist_ok=True)
    lines = ['/* Generated at build time from the screen artwork and locale files; do not edit. GPL-2.0-only. */',
             '#ifndef SONOSCDPLAYER_SHUTDOWN_FRAMES_H',
             '#define SONOSCDPLAYER_SHUTDOWN_FRAMES_H',
             '#include <stddef.h>',
             '#include <stdint.h>',
             f'#define SHUTDOWN_FRAME_WIDTH {width}u',
             f'#define SHUTDOWN_FRAME_HEIGHT {height}u',
             f'#define SHUTDOWN_FRAME_BYTES {byte_count}u',
             f'#define SHUTDOWN_FRAME_FORMAT "{pixel_format}"',
             f'#define SHUTDOWN_DEFAULT_LANGUAGE "{default}"']

    def emit(name, frame_bytes):
        lines.append(f'static const uint8_t {name}[{len(frame_bytes)}] = {{')
        for offset in range(0, len(frame_bytes), 16):
            row_bytes = frame_bytes[offset:offset + 16]
            lines.append('    ' + ', '.join(f'0x{byte_value:02x}' for byte_value in row_bytes) + ',')
        lines.append('};')

    for lang in languages:
        for name, path in sources.items():
            if pixel_format == 'hd44780-text':
                # Character LCD: the text alone (the artwork cannot be shown).
                frame_bytes = character_system_frame_bytes(name, lang, config)
            else:
                frame_bytes = native_frame_bytes(
                    system_screen_image(name, lang, config, artwork=path), config)
            if len(frame_bytes) != byte_count:
                raise ValueError(f'{name} frame has {len(frame_bytes)} bytes, expected {byte_count}')
            emit(f'shutdown_frame_{name}_{identifiers[lang]}', frame_bytes)
    lines += ['struct shutdown_frame_set {',
              '    const char *language;',
              '    const uint8_t *wait, *final, *reboot, *transition, *safe;',
              '};',
              'static const struct shutdown_frame_set shutdown_frame_sets[] = {']
    for lang in languages:
        ident = identifiers[lang]
        lines.append(f'    {{"{lang}", shutdown_frame_wait_{ident}, shutdown_frame_final_{ident}, '
                     f'shutdown_frame_reboot_{ident}, shutdown_frame_transition_{ident}, '
                     f'shutdown_frame_safe_{ident}}},')
    lines += ['};',
              f'#define SHUTDOWN_FRAME_SET_COUNT {len(languages)}u',
              '#endif']
    output.write_text('\n'.join(lines) + '\n', encoding='ascii')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--backend', choices=['ssd1327', 'ssd1351', 'sh1107', 'st7735s', 'gc9a01',
                                              'hd44780_16x2', 'hd44780_20x4'], default=None, help='compatibility only; normal builds select from --display-config')
    parser.add_argument('--display-config', type=Path)
    parser.add_argument('--wait', type=Path, required=True)
    parser.add_argument('--final', type=Path, required=True)
    parser.add_argument('--reboot', type=Path, required=True)
    parser.add_argument('--transition', type=Path, required=True)
    parser.add_argument('--safe', type=Path, default=None,
                        help='artwork of the last power-off frame ("safe to unplug now")')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--language', default=None,
                        help='fallback language when no language was chosen in the menu '
                             '(default: [ui] language from ui.toml)')
    args = parser.parse_args()
    from sonoscdplayer.hardware.displays.pins import load_display_pins
    config = load_display_pins(args.display_config) if args.display_config else None
    backend = config.controller if config else (args.backend or 'ssd1327')
    if config and args.backend and args.backend != config.controller:
        parser.error('--backend conflicts with --display-config')
    generate(args.wait, args.final, args.reboot, args.transition, args.output, backend,
             args.language, display_config=config, safe_to_unplug=args.safe)


if __name__ == '__main__':
    main()
