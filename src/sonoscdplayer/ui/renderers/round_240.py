"""240x240 round color projection of semantic screens (GC9A01); rendering only.

Follows the design reference docs/design/round_240_reference.png: player
status with cover and a progress ring along the edge, menus as three
centered rows with a highlighted pill for the focused row, a footer band
across the bottom of the circle, the volume as a large number with a ring,
and notices with a drawn symbol.

Shapes (ring, pills, symbols) are drawn at SHAPE_SCALE times the size and
scaled down, so their edges are smooth; text is drawn at the display size
with antialiasing. Everything outside the circle stays black.
"""
from __future__ import annotations

import math

from PIL import Image, ImageDraw

from sonoscdplayer.ui.i18n import Translator
from sonoscdplayer.ui.menu.marquee import MARQUEE_CLOCK, Marquee
from sonoscdplayer.ui.renderers import theme as themes
from sonoscdplayer.ui.renderers.oled_128 import _blank_disc, font
from sonoscdplayer.ui.renderers.semantic_status_parts import (information_rows,
                                                              is_player_status, notice_lines,
                                                              title_for_status, volume_level)
from sonoscdplayer.ui.screens.semantic_screen import SemanticScreen

SIZE = (240, 240)
CENTER = 120
RADIUS = 120
SHAPE_SCALE = 4

RING_RADIUS = 115           # middle of the progress ring
RING_WIDTH = 5
COVER_SIDE = 58

MENU_FIRST_ROW_CENTER_Y = 84
MENU_ROW_DISTANCE = 38
MENU_ROW_HEIGHT = 30
MENU_VISIBLE_ROWS = 3
FOOTER_BAND_TOP = 186

# Menu entries that open another page get a ">" at the right edge.
ENTRIES_OPENING_A_PAGE = frozenset((
    'menu.targets', 'menu.network', 'menu.settings', 'menu.language',
    'menu.reset_disc', 'network.status', 'network.setup', 'menu.review'))
POWER_MENU_SYMBOLS = {'menu.standby': 'moon', 'menu.poweroff': 'power',
                      'menu.reboot': 'restart'}


def circle_half_width(y, *, inset=0):
    """Half the width of the circle at row ``y`` (minus ``inset`` on each side)."""
    distance = abs(y - CENTER + .5)
    if distance >= RADIUS:
        return 0
    return max(0, int(math.sqrt(RADIUS * RADIUS - distance * distance)) - inset)


def text_box_inside_circle(top, height, *, inset=8, maximum_width=None):
    """Centered (x, y, width, height) whose corners all lie inside the circle."""
    half = min(circle_half_width(top, inset=inset),
               circle_half_width(top + height - 1, inset=inset))
    if maximum_width is not None:
        half = min(half, maximum_width // 2)
    return (CENTER - half, top, max(1, 2 * half), height)


def visible_menu_rows(screen):
    """Indexes of the visible menu rows; the focused row stays visible."""
    focus = next((i for i, screen_item in enumerate(screen.items) if screen_item.focused), None)
    if screen.items and focus is None:
        raise ValueError('round menu needs a focused item')
    start = max(0, min((focus or 0) - 1, len(screen.items) - MENU_VISIBLE_ROWS))
    return range(start, min(len(screen.items), start + MENU_VISIBLE_ROWS))


def _clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f'{minutes}:{seconds:02d}'


class ShapeLayer:
    """Drawing surface at SHAPE_SCALE times the size, for smooth edges."""

    def __init__(self, background):
        self.image = Image.new('RGB', tuple(side * SHAPE_SCALE for side in SIZE), background)
        self.draw = ImageDraw.Draw(self.image)

    @staticmethod
    def scaled(*values):
        """Coordinates scaled to the oversampled layer."""
        return tuple(round(value * SHAPE_SCALE) for value in values)

    def rounded_rectangle(self, box, radius, fill):
        """Draw a filled rounded rectangle (display coordinates)."""
        self.draw.rounded_rectangle(self.scaled(*box), radius=radius * SHAPE_SCALE, fill=fill)

    def rectangle(self, box, fill):
        """Draw a filled rectangle (display coordinates)."""
        self.draw.rectangle(self.scaled(*box), fill=fill)

    def line(self, points, fill, width):
        """Draw a line through ``points`` (display coordinates)."""
        self.draw.line(self.scaled(*points), fill=fill, width=round(width * SHAPE_SCALE))

    def ring(self, fill, *, start_degrees=0, end_degrees=360, radius=RING_RADIUS,
             width=RING_WIDTH, round_ends=False):
        """Ring segment clockwise from the top (0 degrees = 12 o'clock)."""
        outer = radius + width / 2
        box = self.scaled(CENTER - outer, CENTER - outer, CENTER + outer, CENTER + outer)
        self.draw.arc(box, start_degrees - 90, end_degrees - 90, fill=fill,
                      width=round(width * SHAPE_SCALE))
        if round_ends and end_degrees - start_degrees < 360:
            for degrees in (start_degrees, end_degrees):
                angle = math.radians(degrees - 90)
                x = CENTER + radius * math.cos(angle)
                y = CENTER + radius * math.sin(angle)
                self.circle((x, y), width / 2, fill=fill)

    def circle(self, center, radius, *, fill=None, outline=None, width=1):
        """Draw a circle around ``center`` (display coordinates)."""
        x, y = center
        self.draw.ellipse(self.scaled(x - radius, y - radius, x + radius, y + radius),
                          fill=fill, outline=outline, width=round(width * SHAPE_SCALE))

    def polygon(self, points, *, fill=None, outline=None, width=1):
        """Draw a polygon, filled and/or outlined (display coordinates)."""
        scaled = [self.scaled(x, y) for x, y in points]
        if fill is not None:
            self.draw.polygon(scaled, fill=fill)
        if outline is not None:
            self.draw.line(scaled + scaled[:1], fill=outline, width=round(width * SHAPE_SCALE),
                           joint='curve')

    def finished(self):
        """The layer at display size, black outside the circle."""
        small = self.image.resize(SIZE, Image.Resampling.LANCZOS)
        outside = Image.new('L', tuple(side * SHAPE_SCALE for side in SIZE), 255)
        ImageDraw.Draw(outside).ellipse((0, 0, SIZE[0] * SHAPE_SCALE - 1,
                                         SIZE[1] * SHAPE_SCALE - 1), fill=0)
        outside = outside.resize(SIZE, Image.Resampling.LANCZOS)
        small.paste((0, 0, 0), (0, 0) + SIZE, outside)
        return small


class RoundRenderer:
    """Draws the common screens on a round 240x240 color display (GC9A01)."""

    # The display service adds the cover path to the playback screen.
    shows_cover = True

    def __init__(self, *, theme=None, font_loader=font, language='de'):
        self.theme = theme if theme is not None else themes.current()
        self.font_loader = font_loader
        # Set per frame by the display service (the menu language can change).
        self.language = language
        self.marquee = Marquee()

    # -- text -------------------------------------------------------------
    def _text(self, canvas, box, value, *, size=14, bold=False, fill=None,
              align='center', scroll=False, elapsed=0):
        """Text in ``box``: centered if it fits, else cut (or scrolled)."""
        x, y, width, height = box
        if not (0 <= x < 240 and 0 <= y < 240 and 0 < width <= 240 - x
                and 0 < height <= 240 - y):
            raise ValueError('text viewport outside round canvas')
        if not value:
            return
        value = str(value)
        face = self.font_loader(size, bold)
        mask = Image.new('L', (width, height), 0)
        draw = ImageDraw.Draw(mask)
        draw.fontmode = 'L'
        left, top, right, bottom = draw.textbbox((0, 0), value, font=face)
        ink_width = right - left
        if scroll and elapsed is None:
            elapsed = MARQUEE_CLOCK.elapsed((x, y, width, height, size, bold, value),
                                            overflows=ink_width > width)
        if ink_width > width:
            offset = -(self.marquee.offset(ink_width, width, elapsed) if scroll else 0)
        elif align == 'center':
            offset = (width - ink_width) // 2
        elif align == 'right':
            offset = width - ink_width
        else:
            offset = 0
        draw.text((offset - left, max(0, (height - (bottom - top)) // 2) - top), value,
                  font=face, fill=255)
        canvas.paste(fill or self.theme.primary, (x, y, x + width, y + height), mask)

    def _text_width(self, value, *, size, bold=False):
        face = self.font_loader(size, bold)
        left, _, right, _ = ImageDraw.Draw(Image.new('L', (1, 1))).textbbox(
            (0, 0), str(value), font=face)
        return right - left

    # -- shared parts -----------------------------------------------------
    def _heading(self, canvas, value, elapsed):
        self._text(canvas, text_box_inside_circle(25, 20, inset=2), value, size=15,
                   bold=True, fill=self.theme.accent, scroll=True, elapsed=elapsed)

    def _separator(self, shapes, y, *, half_width=50):
        shapes.line((CENTER - half_width, y, CENTER + half_width, y),
                    fill=self.theme.muted, width=1)

    def _footer_band(self, shapes, canvas_jobs, text, elapsed):
        """Band across the bottom of the circle with one line of text."""
        shapes.rectangle((0, FOOTER_BAND_TOP, 240, 240), fill=self.theme.surface)
        canvas_jobs.append(lambda canvas: self._text(
            canvas, text_box_inside_circle(FOOTER_BAND_TOP + 5, 17, inset=10), text,
            size=12, bold=True, fill=self.theme.accent, scroll=True, elapsed=elapsed))

    # -- symbols (drawn on the shape layer) ------------------------------------
    def _playback_symbol(self, shapes, x, y, size, state, fill):
        if state == 'playing':
            shapes.polygon(((x, y), (x, y + size), (x + size * .9, y + size / 2)), fill=fill)
        elif state == 'paused':
            bar = size * .32
            shapes.rectangle((x, y, x + bar, y + size), fill=fill)
            shapes.rectangle((x + size - bar, y, x + size, y + size), fill=fill)
        else:
            shapes.rectangle((x, y, x + size, y + size), fill=fill)

    def _checkbox(self, shapes, x, y, checked, color):
        shapes.draw.rounded_rectangle(shapes.scaled(x, y, x + 13, y + 13), radius=3 * SHAPE_SCALE,
                                      outline=color, width=round(1.6 * SHAPE_SCALE))
        if checked:
            shapes.line((x + 3, y + 7, x + 5.6, y + 9.8), fill=color, width=1.8)
            shapes.line((x + 5.6, y + 9.8, x + 10.4, y + 3.8), fill=color, width=1.8)

    def _menu_symbol(self, shapes, name, x, y, color, background):
        """Small symbol centered at (x, y): back, moon, power, restart, more."""
        if name == 'back':
            shapes.line((x + 3, y - 6, x - 3, y), fill=color, width=1.8)
            shapes.line((x - 3, y, x + 3, y + 6), fill=color, width=1.8)
        elif name == 'more':
            shapes.line((x - 3, y - 6, x + 3, y), fill=color, width=1.8)
            shapes.line((x + 3, y, x - 3, y + 6), fill=color, width=1.8)
        elif name == 'moon':
            shapes.circle((x, y), 7, fill=color)
            shapes.circle((x + 4, y - 3), 6, fill=background)
        elif name == 'power':
            shapes.draw.arc(shapes.scaled(x - 7, y - 6, x + 7, y + 8), -50, 230, fill=color,
                            width=round(1.8 * SHAPE_SCALE))
            shapes.line((x, y - 8, x, y + 1), fill=color, width=1.8)
        elif name == 'restart':
            shapes.draw.arc(shapes.scaled(x - 7, y - 7, x + 7, y + 7), -60, 250, fill=color,
                            width=round(1.8 * SHAPE_SCALE))
            shapes.polygon(((x + 1, y - 10), (x + 6, y - 6), (x + 1, y - 3)), fill=color)

    def _notice_symbol(self, shapes, severity, center_y, size):
        theme = self.theme
        if severity == 'success':
            shapes.circle((CENTER, center_y), size / 2 - 2, outline=theme.playing, width=4)
            shapes.line((CENTER - size * .22, center_y + size * .01,
                         CENTER - size * .06, center_y + size * .17), fill=theme.playing, width=4.5)
            shapes.line((CENTER - size * .06, center_y + size * .17,
                         CENTER + size * .24, center_y - size * .15), fill=theme.playing, width=4.5)
            shapes.circle((CENTER - size * .06, center_y + size * .17), 2.2, fill=theme.playing)
        elif severity in ('warning', 'error'):
            top, bottom, half = center_y - size * .45, center_y + size * .42, size * .52
            shapes.polygon(((CENTER, top), (CENTER + half, bottom), (CENTER - half, bottom)),
                           outline=theme.warning, width=3.5)
            shapes.line((CENTER, center_y - size * .16, CENTER, center_y + size * .12),
                        fill=theme.warning, width=4)
            shapes.circle((CENTER, center_y + size * .26), 2.6, fill=theme.warning)
        else:
            shapes.circle((CENTER, center_y), size / 2 - 2, outline=theme.accent, width=4)
            shapes.line((CENTER, center_y - size * .05, CENTER, center_y + size * .24),
                        fill=theme.accent, width=4)
            shapes.circle((CENTER, center_y - size * .2), 2.8, fill=theme.accent)

    def _speaker_symbol(self, shapes, x, y, color):
        shapes.polygon(((x - 10, y - 4), (x - 5, y - 4), (x + 2, y - 10), (x + 2, y + 10),
                        (x - 5, y + 4), (x - 10, y + 4)), fill=color)
        for radius in (6, 11):
            shapes.draw.arc(shapes.scaled(x + 2 - radius, y - radius, x + 2 + radius, y + radius),
                            -45, 45, fill=color, width=round(2 * SHAPE_SCALE))

    # -- screens ---------------------------------------------------------------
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
        shapes = ShapeLayer(self.theme.background)
        text_jobs = []
        if screen.kind == 'menu' and screen.message:
            # Feedback on a menu fills the screen, as on the other small displays.
            self._notice(shapes, text_jobs, screen.heading, screen.message,
                         screen.severity or 'info', '', elapsed)
        elif screen.kind == 'menu':
            self._menu(shapes, text_jobs, screen, elapsed)
        elif screen.screen_name == 'volume':
            self._volume(shapes, text_jobs, screen, elapsed)
        elif screen.kind == 'notice':
            self._notice(shapes, text_jobs, screen.heading, screen.message,
                         screen.severity or 'info', screen.footer, elapsed)
        elif is_player_status(screen):
            self._player(shapes, text_jobs, screen, elapsed)
        else:
            self._information(shapes, text_jobs, screen, elapsed)
        canvas = shapes.finished()
        for job in text_jobs:
            job(canvas)
        return canvas

    def _player(self, shapes, text_jobs, screen, elapsed):
        theme = self.theme
        values = {screen_item.key: screen_item.value for screen_item in screen.items}
        state = values.get('playback') or 'stopped'
        state_color = {'playing': theme.playing, 'paused': theme.warning}.get(state, theme.secondary)
        current, total = values.get('elapsed_seconds'), values.get('duration_seconds')
        if current is not None and total is not None:
            current, total = int(current), int(total)
            if current < 0 or total < 0:
                raise ValueError('playback times cannot be negative')
        # Progress ring: a dark track, the played part in the state color.
        shapes.ring(theme.surface)
        if state in ('playing', 'paused') and total:
            fraction = min(current, total) / total
            if fraction > 0:
                shapes.ring(state_color, end_degrees=360 * fraction, round_ends=True)
        # Header: playback symbol and track number.
        track = values.get('track') or '--'
        track = '/'.join(part.zfill(2) for part in track.split('/')) if track != '--' else track
        track_width = self._text_width(track.replace('/', ' / '), size=14, bold=True)
        symbol_x = CENTER - (track_width + 18) // 2
        self._playback_symbol(shapes, symbol_x, 21, 10, state,
                              state_color if state != 'stopped' else theme.secondary)
        text_jobs.append(lambda canvas: self._text(
            canvas, (symbol_x + 18, 17, track_width + 2, 18), track.replace('/', ' / '),
            size=14, bold=True, fill=theme.accent, align='left'))
        self._separator(shapes, 41, half_width=48)
        # Cover (or the blank disc) in the middle of the upper half.
        cover_box = (CENTER - COVER_SIDE // 2, 46)
        text_jobs.append(lambda canvas: self._cover(canvas, values.get('cover'), cover_box))
        title = title_for_status(values, self.language)
        text_jobs.append(lambda canvas: self._text(
            canvas, text_box_inside_circle(108, 26, inset=10), title, size=21, bold=True,
            scroll=True, elapsed=elapsed))
        text_jobs.append(lambda canvas: self._text(
            canvas, text_box_inside_circle(135, 18, inset=14),
            values.get('track_artist') or values.get('artist'), size=14,
            fill=theme.secondary, scroll=True, elapsed=elapsed))
        self._separator(shapes, 159, half_width=70)
        if state == 'stopped' or current is None or total is None:
            album = values.get('album')
            stopped = Translator(self.language).translate('status.stopped_short')
            text_jobs.append(lambda canvas: self._text(
                canvas, text_box_inside_circle(165, 20, inset=14), album or stopped, size=15,
                bold=True, fill=theme.accent, scroll=True, elapsed=elapsed))
            if album:
                text_jobs.append(lambda canvas: self._text(
                    canvas, text_box_inside_circle(189, 18, inset=16),
                    values.get('speaker') if state != 'stopped' else stopped,
                    size=13, bold=state == 'stopped', fill=theme.secondary, scroll=True,
                    elapsed=elapsed))
            return
        text_jobs.append(lambda canvas: self._times(canvas, current, total, state_color))
        text_jobs.append(lambda canvas: self._text(
            canvas, text_box_inside_circle(192, 18, inset=18), values.get('speaker'),
            size=13, fill=theme.secondary, scroll=True, elapsed=elapsed))

    def _times(self, canvas, current, total, state_color):
        theme = self.theme
        parts = ((_clock(current), state_color, 20), ('  /  ', theme.muted, 16),
                 (_clock(total), theme.secondary, 18))
        widths = [self._text_width(text, size=size, bold=True) for text, _, size in parts]
        x = CENTER - sum(widths) // 2
        for (text, color, size), width in zip(parts, widths, strict=True):
            self._text(canvas, (x, 163, width + 2, 26), text, size=size, bold=True,
                       fill=color, align='left')
            x += width

    def _cover(self, canvas, path, position):
        from pathlib import Path
        from PIL import ImageOps
        x, y = position
        if path and Path(path).is_file():
            with Image.open(path) as source:
                picture = ImageOps.fit(source.convert('RGB'), (COVER_SIDE, COVER_SIDE),
                                       method=Image.Resampling.LANCZOS)
            canvas.paste(picture, (x, y))
        else:
            disc = _blank_disc(COVER_SIDE * 5 // 6)
            canvas.paste(disc, (x + (COVER_SIDE - disc.width) // 2,
                                y + (COVER_SIDE - disc.height) // 2), disc)

    def _menu(self, shapes, text_jobs, screen, elapsed):
        theme = self.theme
        text_jobs.append(lambda canvas: self._heading(canvas, screen.heading, elapsed))
        self._separator(shapes, 50, half_width=52)
        if not screen.items:
            text_jobs.append(lambda canvas: self._text(
                canvas, text_box_inside_circle(104, 22, inset=20), screen.placeholder,
                size=15, scroll=True, elapsed=elapsed))
        for slot, index in enumerate(visible_menu_rows(screen)):
            screen_item = screen.items[index]
            center_y = MENU_FIRST_ROW_CENTER_Y + slot * MENU_ROW_DISTANCE
            top = center_y - MENU_ROW_HEIGHT // 2
            half = min(circle_half_width(top, inset=18),
                       circle_half_width(top + MENU_ROW_HEIGHT, inset=18), 96)
            left, right = CENTER - half, CENTER + half
            background = theme.background
            foreground = theme.primary if screen_item.enabled else theme.muted
            if screen_item.focused:
                background, foreground = theme.accent, theme.selection_text
                shapes.rounded_rectangle((left, top, right, top + MENU_ROW_HEIGHT), 8, background)
            symbol = None
            if screen.screen_name == 'targets' and screen_item.intent == 'toggle_target':
                self._checkbox(shapes, left + 12, center_y - 7, screen_item.selected,
                               theme.selection_text if screen_item.focused else theme.playing)
                symbol = 'checkbox'
            elif screen.screen_name == 'language' and screen_item.selected:
                shapes.line((left + 13, center_y, left + 16.5, center_y + 4),
                            fill=foreground, width=2)
                shapes.line((left + 16.5, center_y + 4, left + 23, center_y - 4),
                            fill=foreground, width=2)
                symbol = 'check'
            elif screen_item.intent == 'back' or screen_item.key == 'menu.back':
                self._menu_symbol(shapes, 'back', left + 18, center_y, foreground, background)
                symbol = 'back'
            elif screen_item.key in POWER_MENU_SYMBOLS:
                self._menu_symbol(shapes, POWER_MENU_SYMBOLS[screen_item.key], left + 18, center_y,
                                  foreground, background)
                symbol = 'power'
            more = screen_item.key in ENTRIES_OPENING_A_PAGE and screen.screen_name != 'targets'
            if more:
                self._menu_symbol(shapes, 'more', right - 14, center_y, foreground, background)
            text_left = left + (34 if symbol else 10)
            text_right = right - (26 if more else 10)
            if symbol and not more:
                text_right = right - 34   # keep the label centered on the circle
            text_jobs.append(lambda canvas, screen_item=screen_item, box=(
                text_left, top, text_right - text_left, MENU_ROW_HEIGHT), color=foreground:
                self._text(canvas, box, screen_item.label, size=15, bold=screen_item.focused,
                           fill=color, scroll=screen_item.focused, elapsed=elapsed))
        if screen.screen_name == 'targets':
            self._separator(shapes, 176, half_width=70)
            text_jobs.append(lambda canvas: self._text(
                canvas, text_box_inside_circle(184, 18, inset=24),
                screen.subheading or screen.status, size=12, fill=theme.secondary,
                scroll=True, elapsed=elapsed))
        elif screen.footer:
            self._footer_band(shapes, text_jobs, screen.footer, elapsed)

    def _volume(self, shapes, text_jobs, screen, elapsed):
        theme = self.theme
        screen_item = screen.items[0] if screen.items else None
        level = volume_level(screen)
        shapes.ring(theme.surface)
        if level:
            shapes.ring(theme.accent, end_degrees=360 * level / 100, round_ends=True)
        heading = screen.heading or (screen_item.label if screen_item else '')
        text_jobs.append(lambda canvas: self._heading(canvas, heading, elapsed))
        self._separator(shapes, 50, half_width=52)
        self._speaker_symbol(shapes, CENTER - 2, 74, theme.primary)
        text_jobs.append(lambda canvas: self._text(
            canvas, text_box_inside_circle(94, 66, inset=30), str(level), size=60, bold=True))
        self._separator(shapes, 176, half_width=70)
        text_jobs.append(lambda canvas: self._text(
            canvas, text_box_inside_circle(184, 18, inset=24), screen.status or screen.footer,
            size=13, fill=theme.secondary, scroll=True, elapsed=elapsed))

    def _notice(self, shapes, text_jobs, heading, message, severity, footer, elapsed):
        if heading:
            text_jobs.append(lambda canvas: self._heading(canvas, heading, elapsed))
            self._separator(shapes, 50, half_width=52)
        symbol_center = 88 if heading else 66
        self._notice_symbol(shapes, severity, symbol_center, 54)
        first_line_top = symbol_center + 38
        lowest = (FOOTER_BAND_TOP - 4) if footer else 214
        rows = max(1, min(3, (lowest - first_line_top) // 21))
        face = self.font_loader(16, True)
        widest = text_box_inside_circle(first_line_top, 21 * rows, inset=14)[2]
        lines = notice_lines(message, face, widest, rows)
        for row, line in enumerate(lines):
            top = first_line_top + row * 21
            text_jobs.append(lambda canvas, line=line, top=top: self._text(
                canvas, text_box_inside_circle(top, 21, inset=10), line, size=16, bold=True))
        if footer:
            self._footer_band(shapes, text_jobs, footer, elapsed)

    def _information(self, shapes, text_jobs, screen, elapsed):
        """Read-only lists (network status, Wi-Fi setup): label and value lines."""
        theme = self.theme
        text_jobs.append(lambda canvas: self._heading(canvas, screen.heading, elapsed))
        self._separator(shapes, 50, half_width=52)
        for row, (label, value) in enumerate(information_rows(screen)[:4]):
            top = 56 + row * 32
            text_jobs.append(lambda canvas, label=label, top=top: self._text(
                canvas, text_box_inside_circle(top, 15, inset=14), label, size=12,
                fill=theme.secondary, scroll=True, elapsed=elapsed))
            if value:
                text_jobs.append(lambda canvas, value=value, top=top: self._text(
                    canvas, text_box_inside_circle(top + 15, 18, inset=14), value, size=14,
                    bold=True, scroll=True, elapsed=elapsed))
        if screen.footer:
            self._footer_band(shapes, text_jobs, screen.footer, elapsed)
