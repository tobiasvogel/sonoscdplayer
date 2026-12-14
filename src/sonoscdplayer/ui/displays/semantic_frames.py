"""Display frames for panels drawn from semantic screens (SH1107, ST7735S).

The 128x128 displays (SSD1327, SSD1351) have their own Modern Hi-Fi
renderers in display_service. Every other layout draws the same semantic
screens (status, menus, notices, system screens) with a renderer made for
its size and packs them for its controller. The order of precedence (power
menu, shutdown and Wi-Fi setup first, then drive notices, then an open menu,
then the player status) comes from DisplayFrameRouter, so it is the same as
on the 128x128 displays.

Rendering only: no SPI, GPIO, player commands or configuration writes.
"""
from __future__ import annotations

import time

from PIL import Image, ImageOps

from sonoscdplayer.ui.displays.frame_router import DisplayFrameRouter


class SemanticScreenToFrame:
    """Draw a semantic screen with ``renderer`` and pack it with ``pack_image``.

    Has the bridge interface DisplayFrameRouter expects.
    """

    def __init__(self, renderer, pack_image):
        self.renderer = renderer
        self.pack_image = pack_image

    def from_screen(self, screen, *, elapsed=None):
        return self.pack_image(self.renderer.render(screen, elapsed=elapsed))

    def use_language(self, language):
        """Titles like "Track 3" follow the menu language."""
        self.renderer.language = language

    def from_player_status(self, status, *, elapsed=None):
        from sonoscdplayer.ui.menu.player_adapter import project_status
        from sonoscdplayer.ui.renderers.compact_128x64 import compact_screen_from_model
        # The model plus elapsed and total time, for the playback view.
        return self.from_screen(compact_screen_from_model(project_status(status)),
                                elapsed=elapsed)


def renderer_for_layout(layout):
    """The renderer drawing semantic screens for this layout name."""
    if layout == 'compact_128x64':
        from sonoscdplayer.ui.renderers.compact_128x64 import CompactRenderer
        return CompactRenderer()
    if layout == 'landscape_160x128':
        from sonoscdplayer.ui.renderers.landscape_160x128 import LandscapeRenderer
        return LandscapeRenderer()
    raise ValueError(f'no semantic renderer for display layout {layout!r}')


class SemanticDisplayFrames:
    """Everything the display service shows, for one semantic display."""

    def __init__(self, renderer, pack_image, size, *, clock=time.monotonic):
        self.size = size
        self.pack_image = pack_image
        self.screen_to_frame = SemanticScreenToFrame(renderer, pack_image)
        self.router = DisplayFrameRouter('semantic', st_bridge=self.screen_to_frame)
        self.clock = clock
        # Shown again while a screen owner (e.g. manual Wi-Fi entry) draws nothing.
        self.last_frame = None

    def _remember(self, frame):
        if frame is not None:
            self.last_frame = frame
        return frame

    def status_frame(self, state, *, menu=None, language='de', **_square_only_options):
        """Player status, menu or notice with the usual order of precedence."""
        self.screen_to_frame.use_language(language)
        try:
            frame = self.router.frame(state, menu=menu, now=self.clock(), elapsed=None,
                                      language=language)
        except (ValueError, TypeError, KeyError):
            frame = self.notice_frame('status.invalid_player_status', severity='error',
                                      language=language)
        if frame is None:
            frame = self.last_frame or self.system_frame('start', language=language)
        return self._remember(frame)

    def menu_frame(self, menu):
        """The open menu; the last picture while nothing is drawn for it."""
        self.screen_to_frame.use_language(menu.language)
        screen = menu.semantic_screen(now=self.clock())
        if screen is None:
            return self.last_frame or self.system_frame('start', language=menu.language)
        return self._remember(self.screen_to_frame.from_screen(screen))

    def notice_frame(self, key, *, severity='info', params=None, language='de'):
        from sonoscdplayer.ui.notices.notice import Notice
        from sonoscdplayer.ui.screens.semantic_screen import screen_from_notice
        screen = screen_from_notice(Notice(key, severity=severity, params=params or {}),
                                    language=language)
        return self._remember(self.screen_to_frame.from_screen(screen))

    def system_frame(self, name, *, language='de'):
        """Start, shutdown or restart screen as text on this display."""
        from sonoscdplayer.ui.displays.special_screens import startup_or_shutdown_screen
        return self.screen_to_frame.from_screen(
            startup_or_shutdown_screen(name, language=language))

    def image_frame(self, image):
        """Any picture (e.g. a 128x128 system screen) fitted onto the display."""
        rgb = image.convert('RGB')
        fitted = ImageOps.contain(rgb, self.size, method=Image.Resampling.LANCZOS)
        canvas = Image.new('RGB', self.size, 'black')
        canvas.paste(fitted, ((self.size[0] - fitted.width) // 2,
                              (self.size[1] - fitted.height) // 2))
        return self.pack_image(canvas)


def semantic_display_frames(display_pins, backend):
    """SemanticDisplayFrames for the configured controller (``[display]``)."""
    renderer = renderer_for_layout(backend.layout)
    if backend.controller == 'sh1107':
        from sonoscdplayer.hardware.displays.sh1107 import image_to_frame
        from sonoscdplayer.hardware.displays.sh1107_backend import sh1107_config
        config = sh1107_config(display_pins)
        return SemanticDisplayFrames(renderer, lambda image: image_to_frame(image, config),
                                     config.size)
    if backend.controller == 'st7735s':
        from sonoscdplayer.hardware.displays.st7735s import image_to_frame
        from sonoscdplayer.hardware.displays.st7735s_backend import st7735s_config
        config = st7735s_config(display_pins)
        return SemanticDisplayFrames(renderer, lambda image: image_to_frame(image, config),
                                     config.size)
    raise ValueError(f'{backend.controller} is not drawn from semantic screens')
