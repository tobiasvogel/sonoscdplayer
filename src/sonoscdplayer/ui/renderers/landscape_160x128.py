"""160x128 color projection of semantic screens; rendering only, no actions."""
from __future__ import annotations

import math
from PIL import Image, ImageDraw

from sonoscdplayer.ui.menu.marquee import MARQUEE_CLOCK, Marquee
from sonoscdplayer.ui.renderers.oled_128 import font
from sonoscdplayer.ui.screens.semantic_screen import SemanticScreen
from sonoscdplayer.ui.renderers import theme as themes
from sonoscdplayer.ui.renderers.semantic_status_parts import (
    NOTICE_SYMBOLS, draw_playback_symbol, information_rows, is_player_status, notice_lines,
    title_for_status, volume_level)

SIZE = (160, 128)
MENU_TOP, MENU_STEP, MENU_HEIGHT, MENU_ROWS = 34, 23, 20, 3


def menu_window(screen):
    """Indexes of the visible menu rows; the focused row stays visible."""
    focus = next((i for i, screen_item in enumerate(screen.items) if screen_item.focused), None)
    if screen.items and focus is None:
        raise ValueError('landscape menu needs a focused item')
    start = max(0, min((focus or 0)-1, len(screen.items)-MENU_ROWS))
    return range(start, min(len(screen.items), start+MENU_ROWS))


class LandscapeRenderer:
    """Draws the common screens on a 160x128 color display (ST7735S)."""
    def __init__(self, *, theme=None, font_loader=font, language='de'):
        self.theme = theme if theme is not None else themes.current()
        self.font_loader = font_loader
        # Set per frame by the display service (the menu language can change).
        self.language = language
        self.marquee = Marquee()

    def _text(self, canvas, box, value, *, size=11, bold=False,
              fill=None, background=None, scroll=False, elapsed=0):
        x, y, width, height = box
        if not (0 <= x < 160 and 0 <= y < 128 and 0 < width <= 160-x
                and 0 < height <= 128-y):
            raise ValueError('text viewport outside landscape canvas')
        if not value:
            return
        layer = Image.new('RGB', (width, height), background or self.theme.background)
        draw = ImageDraw.Draw(layer)
        face = self.font_loader(size, bold)
        value = str(value)
        left, top, right, bottom = draw.textbbox((0, 0), value, font=face)
        if scroll and elapsed is None:
            # Live display: each scrolling text keeps its own start time.
            elapsed = MARQUEE_CLOCK.elapsed((x, y, width, height, size, bold, value),
                                            overflows=right-left > width)
        offset = self.marquee.offset(right-left, width, elapsed) if scroll else 0
        draw.text((-left-offset, max(0, (height-(bottom-top))//2)-top), value,
                  font=face, fill=fill or self.theme.primary)
        canvas.paste(layer, (x, y))

    @staticmethod
    def _time(value):
        minutes, seconds = divmod(value, 60)
        return f'{minutes}:{seconds:02d}'

    def render(self, screen, *, elapsed=0):
        """The screen as RGB image; ``elapsed`` drives text scrolling.

        ``elapsed=None`` (live display) times every scrolling text on the
        shared marquee clock, so the display loop refreshes fast enough.
        """
        if not isinstance(screen, SemanticScreen):
            raise TypeError('expected SemanticScreen')
        if elapsed is not None and (not isinstance(elapsed, (int, float))
                                    or not math.isfinite(elapsed) or elapsed < 0):
            raise ValueError('animation time must be finite and nonnegative')
        theme = self.theme
        canvas = Image.new('RGB', SIZE, theme.background)
        draw = ImageDraw.Draw(canvas)
        text = lambda box, value, **kw: self._text(canvas, box, value, elapsed=elapsed, **kw)
        if screen.kind == 'menu':
            text((4, 1, 152, 15), screen.heading, size=12, bold=True)
            draw.line((0, 18, 159, 18), fill=theme.muted)
            text((4, 20, 152, 11), screen.subheading, size=9, fill=theme.secondary)
            if not screen.items:
                text((4, 48, 152, 18), screen.placeholder, scroll=True)
            for slot, index in enumerate(menu_window(screen)):
                screen_item = screen.items[index]
                y = MENU_TOP+slot*MENU_STEP
                background = theme.accent if screen_item.focused else theme.background
                foreground = theme.selection_text if screen_item.focused else theme.primary
                if screen_item.focused:
                    draw.rectangle((2, y, 157, y+MENU_HEIGHT-1), fill=background)
                text((6, y, 10, MENU_HEIGHT), '>' if screen_item.focused else '',
                     fill=foreground, background=background)
                text((20, y, 118, MENU_HEIGHT), screen_item.label, fill=foreground,
                     background=background, scroll=screen_item.focused)
                if screen_item.intent != 'back':
                    draw.rectangle((143, y+5, 152, y+14), outline=foreground)
                    if screen_item.selected:
                        draw.rectangle((146, y+8, 149, y+11), fill=foreground)
            draw.line((0, 108, 159, 108), fill=theme.muted)
            text((4, 112, 122, 12), screen.message or screen.status or screen.footer,
                 size=9, fill=theme.secondary, scroll=True)
            if screen.items:
                focus = next(i for i, screen_item in enumerate(screen.items) if screen_item.focused)
                text((130, 112, 26, 12), f'{focus+1}/{len(screen.items)}', size=9, fill=theme.accent)
        elif screen.screen_name == 'volume':
            text((4, 1, 152, 15), screen.items[0].label if screen.items else '',
                 size=12, bold=True)
            draw.line((0, 18, 159, 18), fill=theme.muted)
            level = volume_level(screen)
            text((4, 28, 152, 50), str(level), size=40, bold=True)
            draw.rectangle((10, 90, 149, 97), fill=theme.surface)
            if level:
                draw.rectangle((10, 90, 9 + round(140 * level / 100), 97), fill=theme.accent)
        elif screen.kind == 'idle' and not is_player_status(screen):
            text((4, 1, 152, 15), screen.heading, size=12, bold=True, scroll=True)
            draw.line((0, 18, 159, 18), fill=theme.muted)
            for row, (label, value) in enumerate(information_rows(screen)[:4]):
                top = 22 + row * 21
                if value:
                    text((4, top, 152, 10), label, size=9, fill=theme.secondary)
                    text((4, top + 10, 152, 11), value, size=10, bold=True, scroll=True)
                else:
                    text((4, top, 152, 20), label, size=10, scroll=True)
            draw.line((0, 108, 159, 108), fill=theme.muted)
            text((4, 112, 152, 12), screen.status or screen.footer, size=9,
                 fill=theme.secondary, scroll=True)
        elif screen.kind in ('playback', 'idle'):
            values = {screen_item.key: screen_item.value for screen_item in screen.items}
            state = values.get('playback', 'stopped')
            text((4, 1, 136, 15), 'CD '+(values.get('track') or '--'), size=12, bold=True)
            draw_playback_symbol(draw, (145, 3, 11), state,
                                 theme.playing if state == 'playing' else theme.secondary)
            draw.line((0, 18, 159, 18), fill=theme.muted)
            text((4, 23, 152, 12), values.get('album'), size=10, fill=theme.secondary, scroll=True)
            text((4, 41, 152, 18), title_for_status(values, self.language),
                 size=14, bold=True, scroll=True)
            text((4, 64, 152, 14), values.get('artist'), fill=theme.secondary, scroll=True)
            text((4, 85, 152, 13), values.get('speaker'), size=10, fill=theme.accent, scroll=True)
            current, total = values.get('elapsed_seconds'), values.get('duration_seconds')
            if current is not None and total is not None:
                current, total = int(current), int(total)
                if current < 0 or total < 0:
                    raise ValueError('playback times cannot be negative')
                draw.rectangle((4, 105, 155, 109), fill=theme.surface)
                filled = round(152*min(current, total)/total) if total else 0
                if filled:
                    draw.rectangle((4, 105, 3+filled, 109), fill=theme.accent)
                text((4, 114, 152, 12), f'{self._time(current)} / {self._time(total)}',
                     size=10, fill=theme.secondary)
        elif screen.kind == 'notice':
            tone = {'error': theme.warning, 'warning': theme.warning, 'success': theme.playing}.get(
                screen.severity, theme.accent)
            text((4, 1, 18, 16), NOTICE_SYMBOLS.get(screen.severity, NOTICE_SYMBOLS['info']),
                 size=13, bold=True, fill=tone)
            text((24, 1, 132, 16), screen.heading, bold=True, fill=tone, scroll=True)
            draw.line((0, 18, 159, 18), fill=theme.muted)
            rows = 5 if screen.footer else 6
            for row, line in enumerate(notice_lines(screen.message, self.font_loader(12, False),
                                                    152, rows)):
                text((4, 24 + 16 * row, 152, 16), line, size=12)
            text((4, 112, 152, 12), screen.footer, size=9, fill=theme.secondary)
        return canvas
