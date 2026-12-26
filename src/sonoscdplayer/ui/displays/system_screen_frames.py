"""Start and shutdown screens as native display bytes, for every controller.

The firmware boot splash and the C shutdown programs send these bytes to
the panel without Python, so they are built here in the panel's own order:

  SSD1327, SSD1351   the 128x128 system screens (icon and text)
  ST7735S            the same 128x128 screen in color, centered on 160x128
  SH1107             icon left and text right on 128x64 (compose_wide_image)
  GC9A01             icon and text laid out for the round 240x240 panel
                     (compose_round_image), inside the visible circle
  HD44780            the text alone, centered (character_system_frame_bytes);
                     the frame starts with the LCD's own characters (CGRAM)
"""
from __future__ import annotations

from PIL import Image, ImageOps

from sonoscdplayer.hardware.displays.runtime import backend_for


def _character_size(display_pins):
    from sonoscdplayer.hardware.displays.hd44780 import SIZES
    return SIZES[backend_for(display_pins.controller).layout.removeprefix('character_')]


def character_system_frame_bytes(name, language, display_pins):
    """The shutdown text ``name`` for a character LCD: CGRAM, then the rows' codes."""
    from sonoscdplayer.hardware.displays.hd44780 import custom_character_bytes, encode_row
    from sonoscdplayer.ui import system_screens
    from sonoscdplayer.ui.displays.semantic_frames import renderer_for_layout
    from sonoscdplayer.ui.screens.semantic_screen import SemanticScreen
    renderer = renderer_for_layout(backend_for(display_pins.controller).layout)
    renderer.language = language
    screen = SemanticScreen('notice', message=system_screens.screen_text(name, language),
                            severity='info', screen_name='system')
    frame = renderer.render(screen, elapsed=0)
    return custom_character_bytes() + b''.join(encode_row(line) for line in frame.lines)


def frame_geometry(display_pins):
    """(width, height, byte count, pixel format) of one native frame.

    For a character LCD: columns, rows, CGRAM plus one byte per cell.
    """
    controller = display_pins.controller
    if backend_for(controller).layout.startswith('character_'):
        from sonoscdplayer.hardware.displays.hd44780 import custom_character_bytes
        columns, rows = _character_size(display_pins)
        return columns, rows, len(custom_character_bytes()) + columns * rows, 'hd44780-text'
    if controller == 'sh1107':
        return 128, 64, 1024, 'mono1-vlsb'
    if controller == 'st7735s':
        return 160, 128, 160 * 128 * 2, 'rgb565'
    if controller == 'gc9a01':
        return 240, 240, 240 * 240 * 2, 'rgb565'
    color = backend_for(controller).color
    return 128, 128, 32768 if color else 8192, backend_for(controller).pixel_format


def fit_onto_panel(image, size):
    """Any picture centered on a black panel of ``size``, aspect ratio kept."""
    rgb = image.convert('RGB')
    fitted = ImageOps.contain(rgb, size, method=Image.Resampling.LANCZOS)
    canvas = Image.new('RGB', size, 'black')
    canvas.paste(fitted, ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2))
    return canvas


def native_frame_bytes(image, display_pins):
    """``image`` (any size) as the bytes the panel expects, rotation included."""
    controller = display_pins.controller
    if controller == 'sh1107':
        from sonoscdplayer.hardware.displays.sh1107 import image_to_frame, native_bytes
        from sonoscdplayer.hardware.displays.sh1107_backend import sh1107_config
        config = sh1107_config(display_pins)
        return bytes(native_bytes(image_to_frame(fit_onto_panel(image, config.size), config),
                                  config))
    if controller == 'st7735s':
        from sonoscdplayer.hardware.displays.st7735s import image_to_frame, native_bytes
        from sonoscdplayer.hardware.displays.st7735s_backend import st7735s_config
        config = st7735s_config(display_pins)
        return bytes(native_bytes(image_to_frame(fit_onto_panel(image, config.size), config),
                                  config))
    if controller == 'gc9a01':
        from sonoscdplayer.hardware.displays.gc9a01 import (gc9a01_config, image_to_frame,
                                                            native_bytes)
        config = gc9a01_config(display_pins)
        return bytes(native_bytes(image_to_frame(fit_onto_panel(image, config.size), config),
                                  config))
    from sonoscdplayer.hardware.displays.frames import image_to_frame
    frame = image_to_frame(image, color=backend_for(controller).color)
    if controller == 'ssd1351':
        from sonoscdplayer.hardware.displays.ssd1351 import DisplayConfig, native_bytes
        return bytes(native_bytes(frame, DisplayConfig(rotation=display_pins.rotation,
                                                       color_order=display_pins.color_order)))
    return bytes(frame.data)


def system_screen_image(name, language, display_pins, artwork=None):
    """The localized system screen ``name`` laid out for the configured panel."""
    from sonoscdplayer.ui import system_screens
    color = backend_for(display_pins.controller).color
    if artwork is None:
        artwork = system_screens.DATA_DIR / system_screens.SCREENS[name][0]
    text = system_screens.screen_text(name, language)
    if display_pins.controller == 'sh1107':
        return system_screens.compose_wide_image(artwork, text, (128, 64), grayscale=True)
    if display_pins.controller == 'gc9a01':
        return system_screens.compose_round_image(artwork, text)
    return system_screens.compose_image(artwork, text, grayscale=not color)
