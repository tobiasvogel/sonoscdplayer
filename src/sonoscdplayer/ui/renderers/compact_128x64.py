"""Bounded monochrome 128x64 projection of existing semantic screens.

This renderer only draws data. It does not navigate menus or execute intents.
"""
from __future__ import annotations

import math
from PIL import Image, ImageDraw

from sonoscdplayer.ui.menu.marquee import MARQUEE_CLOCK, Marquee
from sonoscdplayer.ui.screens.model import DisplayModel
from sonoscdplayer.ui.renderers.oled_128 import font
from sonoscdplayer.ui.screens.semantic_screen import SemanticScreen, ScreenItem, screen_from_display_model
from sonoscdplayer.ui.renderers.semantic_status_parts import (
    NOTICE_SYMBOLS, draw_playback_symbol, information_rows, is_player_status, notice_lines,
    title_for_status, volume_level)

SIZE = (128, 64)
MENU_TOP, MENU_STEP, MENU_HEIGHT, MENU_ROWS = 14, 12, 12, 3


def compact_screen_from_model(model: DisplayModel) -> SemanticScreen:
    """Extend the common bridge with optional playback times, in seconds."""
    from dataclasses import replace
    screen = screen_from_display_model(model)
    if model.screen not in ('idle', 'playback') or not model.disc_present:
        return screen
    times = []
    for field_name, value in (('elapsed_seconds', model.elapsed_seconds),
                              ('duration_seconds', model.duration_seconds)):
        if value is not None:
            if type(value) is not int or value < 0:
                raise ValueError('playback time must be a nonnegative integer')
            times.append(ScreenItem(field_name, field_name, value=str(value)))
    return replace(screen, items=screen.items + tuple(times))


def menu_window(screen):
    """Three rows with focus visible; selected and focused remain independent."""
    focused = [i for i, screen_item in enumerate(screen.items) if screen_item.focused]
    if screen.items and not focused:
        raise ValueError('compact menu needs a focused item')
    focus = focused[0] if focused else 0
    start = max(0, min(focus - 1, len(screen.items) - MENU_ROWS))
    return range(start, min(len(screen.items), start + MENU_ROWS))


class CompactRenderer:
    """Draws the common screens on a monochrome 128x64 display (SH1107)."""
    def __init__(self, *, font_loader=font, language='de'):
        self.font_loader = font_loader
        # Set per frame by the display service (the menu language can change).
        self.language = language
        self.marquee = Marquee()

    def _text(self, canvas, box, value, *, size=10, bold=False,
              inverted=False, scroll=False, elapsed=0):
        x, y, width, height = box
        if not (0 <= x < 128 and 0 <= y < 64 and 0 < width <= 128-x
                and 0 < height <= 64-y):
            raise ValueError('text viewport outside compact canvas')
        if not value:
            return
        face = self.font_loader(size, bold)
        layer = Image.new('1', (width, height), int(inverted))
        draw = ImageDraw.Draw(layer)
        value = str(value)
        left, top, right, bottom = draw.textbbox((0, 0), value, font=face)
        ink_width = right - left
        if scroll and elapsed is None:
            # Live display: each scrolling text keeps its own start time.
            elapsed = MARQUEE_CLOCK.elapsed((x, y, width, height, size, bold, value),
                                            overflows=ink_width > width)
        offset = self.marquee.offset(ink_width, width, elapsed) if scroll else 0
        draw.text((-left-offset, max(0, (height-(bottom-top))//2)-top),
                  value, font=face, fill=int(not inverted))
        canvas.paste(layer, (x, y))

    @staticmethod
    def _time(value):
        minutes, seconds = divmod(value, 60)
        return f'{minutes}:{seconds:02d}'

    def render(self, screen: SemanticScreen, *, elapsed=0):
        """The screen as 1-bit image; ``elapsed`` drives text scrolling.

        ``elapsed=None`` (live display) times every scrolling text on the
        shared marquee clock, so the display loop refreshes fast enough.
        """
        if not isinstance(screen, SemanticScreen):
            raise TypeError('expected SemanticScreen')
        if elapsed is not None and (not isinstance(elapsed, (int, float))
                                    or not math.isfinite(elapsed) or elapsed < 0):
            raise ValueError('animation time must be finite and nonnegative')
        canvas = Image.new('1', SIZE)
        draw = ImageDraw.Draw(canvas)
        text = lambda box, value, **kw: self._text(canvas, box, value, elapsed=elapsed, **kw)
        if screen.kind == 'menu':
            text((2, 0, 124, 11), screen.heading, bold=True)
            draw.line((0, 11, 127, 11), fill=1)
            indices = menu_window(screen)
            if not screen.items:
                text((2, 25, 124, 12), screen.placeholder, scroll=True)
            for slot, index in enumerate(indices):
                screen_item = screen.items[index]
                y = MENU_TOP + slot * MENU_STEP
                if screen_item.focused:
                    draw.rectangle((0, y, 127, y+MENU_HEIGHT-1), fill=1)
                text((1, y, 10, MENU_HEIGHT), '>' if screen_item.focused else '',
                     inverted=screen_item.focused)
                text((12, y, 103, MENU_HEIGHT), screen_item.label,
                     inverted=screen_item.focused, scroll=screen_item.focused)
                # Fixed selection indicator at right, independent of focus.
                draw.rectangle((119, y+3, 125, y+9), outline=int(not screen_item.focused))
                if screen_item.selected:
                    draw.rectangle((121, y+5, 123, y+7), fill=int(not screen_item.focused))
            if screen.items:
                focus = next(i for i, screen_item in enumerate(screen.items) if screen_item.focused)
                text((99, 52, 28, 11), f'{focus+1}/{len(screen.items)}', size=9)
            text((1, 52, 96, 11), screen.message or screen.status or screen.footer,
                 size=9, scroll=True)
        elif screen.screen_name == 'volume':
            text((2, 0, 124, 11), screen.items[0].label if screen.items else '', bold=True)
            draw.line((0, 11, 127, 11), fill=1)
            level = volume_level(screen)
            text((2, 14, 124, 30), str(level), size=26, bold=True)
            draw.rectangle((1, 50, 126, 56), outline=1)
            if level:
                draw.rectangle((2, 51, 1 + round(124 * level / 100), 55), fill=1)
        elif screen.kind == 'idle' and not is_player_status(screen):
            text((2, 0, 124, 11), screen.heading, bold=True, scroll=True)
            draw.line((0, 11, 127, 11), fill=1)
            for row, (label, value) in enumerate(information_rows(screen)[:4]):
                line = f'{label}: {value}' if value else label
                text((2, 13 + 10 * row, 124, 10), line, size=9, scroll=True)
            text((1, 54, 126, 10), screen.status or screen.footer, size=9, scroll=True)
        elif screen.kind in ('playback', 'idle'):
            values = {screen_item.key: screen_item.value for screen_item in screen.items}
            state = values.get('playback', 'stopped')
            text((2, 0, 108, 11), 'CD ' + (values.get('track') or '--'), bold=True)
            draw_playback_symbol(draw, (117, 1, 9), state, 1)
            draw.line((0, 11, 127, 11), fill=1)
            text((2, 13, 124, 12), title_for_status(values, self.language),
                 size=11, bold=True, scroll=True)
            text((2, 26, 124, 10), values.get('artist'), scroll=True)
            text((2, 38, 124, 10), values.get('speaker'), size=9, scroll=True)
            current, total = values.get('elapsed_seconds'), values.get('duration_seconds')
            if current is not None and total is not None:
                current, total = int(current), int(total)
                if current < 0 or total < 0:
                    raise ValueError('playback times cannot be negative')
                text((2, 49, 124, 10), f'{self._time(current)} / {self._time(total)}', size=9)
                draw.rectangle((1, 61, 126, 63), outline=1)
                filled = round(124 * min(current, total) / total) if total > 0 else 0
                if filled:
                    draw.line((2, 62, 1+filled, 62), fill=1)
        elif screen.kind == 'notice':
            text((2, 0, 12, 11), NOTICE_SYMBOLS.get(screen.severity, NOTICE_SYMBOLS['info']), bold=True)
            text((16, 0, 110, 11), screen.heading, bold=True, scroll=True)
            draw.line((0, 11, 127, 11), fill=1)
            rows = 3 if screen.footer else 4
            for row, line in enumerate(notice_lines(screen.message, self.font_loader(10, False),
                                                    124, rows)):
                text((2, 14 + 12 * row, 124, 12), line)
            text((2, 52, 124, 12), screen.footer, size=9)
        return canvas
