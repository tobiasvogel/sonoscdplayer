"""Semantic screens on a character LCD (16x2 or 20x4); rendering only.

Player status and volume have a layout of their own here; menus, notices
and read-only lists use the common character layout
(ui/renderers/character_layout.py). Long texts scroll in a loop, notices
and lists longer than the display turn pages every few seconds.

The result is a CharacterFrame: one string per row, made only of ASCII and
the characters the driver can show (``glyphs``, e.g. umlauts).
"""
from __future__ import annotations

import math
import time

from sonoscdplayer.ui.displays.backend import CharacterFrame, validate_frame
from sonoscdplayer.ui.displays.capabilities import DisplayCapabilities
from sonoscdplayer.ui.menu.marquee import MARQUEE_CLOCK
from sonoscdplayer.ui.renderers.character_layout import (NO_EXTRA_GLYPHS, _page_lines,
                                                         character_page_count, portable_text,
                                                         render_character_screen)
from sonoscdplayer.ui.renderers.semantic_status_parts import (is_player_status,
                                                              title_for_status, volume_level)
from sonoscdplayer.ui.screens.semantic_screen import SemanticScreen

PAGE_SECONDS = 3.0
SCROLL_CELLS_PER_SECOND = 3
SCROLL_PAUSE_SECONDS = 2.0     # a long text first stands still at its beginning
SCROLL_GAP = '   '
MENU_SCROLL_CELLS_PER_SECOND = 2
PLAYBACK_SYMBOLS = {'playing': '▶', 'paused': '⏸', 'stopped': '■'}
PLAIN_PLAYBACK_SYMBOLS = {'playing': '>', 'paused': '=', 'stopped': '#'}


def _clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f'{minutes}:{seconds:02d}'


def scrolling_window(text, width, elapsed):
    """``width`` cells of ``text``; a longer text scrolls in a loop after a pause."""
    if len(text) <= width:
        return text.ljust(width)
    loop = text + SCROLL_GAP
    cycle = SCROLL_PAUSE_SECONDS + len(loop) / SCROLL_CELLS_PER_SECOND
    moving = (elapsed % cycle) - SCROLL_PAUSE_SECONDS
    offset = 0 if moving <= 0 else int(moving * SCROLL_CELLS_PER_SECOND) % len(loop)
    return (loop + loop)[offset:offset + width]


def left_and_right(left, right, width):
    """``left`` at the start and ``right`` at the end of one row."""
    room = width - len(right) - (1 if right else 0)
    if room < 1:
        return right[-width:].rjust(width)
    return left[:room].ljust(room) + (' ' + right if right else '')


class CharacterRenderer:
    """Draws the common screens on a 16x2 or 20x4 character LCD."""

    def __init__(self, columns, rows, *, glyphs=NO_EXTRA_GLYPHS, language='de',
                 clock=time.monotonic):
        self.capabilities = DisplayCapabilities(kind='character', columns=columns, rows=rows,
                                                charset='hd44780-cgram')
        self.columns = columns
        self.rows = rows
        self.glyphs = frozenset(glyphs)
        # Set per frame by the display service (the menu language can change).
        self.language = language
        self.clock = clock

    def _text(self, value):
        return portable_text(str(value or ''), self.glyphs)

    def _symbol(self, state):
        symbols = (PLAYBACK_SYMBOLS if set(PLAYBACK_SYMBOLS.values()) <= self.glyphs
                   else PLAIN_PLAYBACK_SYMBOLS)
        return symbols.get(state, symbols['stopped'])

    def render(self, screen, *, elapsed=0):
        """The screen as CharacterFrame; ``elapsed`` (seconds) drives scrolling and pages.

        ``elapsed=None`` (live display): every scrolling text starts at its
        beginning when it appears (shared marquee clock, which also makes the
        display loop refresh often enough); pages follow the renderer's clock.
        """
        if not isinstance(screen, SemanticScreen):
            raise TypeError('expected SemanticScreen')
        live = elapsed is None
        if live:
            elapsed = self.clock()
        if not isinstance(elapsed, (int, float)) or not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError('animation time must be finite and nonnegative')
        centered = self._centered_system_text(screen)
        if centered is not None:
            rows = centered
        elif screen.screen_name == 'volume':
            rows = self._volume(screen)
        elif screen.screen_name == 'about':
            rows = self._label_above_value(screen, elapsed, live)
        elif is_player_status(screen):
            rows = self._player(screen, None if live else elapsed)
        else:
            pages = character_page_count(screen, self.capabilities, self.glyphs)
            if live and (pages > 1 or self._has_long_text(screen)):
                # Keep the display loop refreshing while pages turn or a row scrolls.
                MARQUEE_CLOCK.elapsed(('character-screen', screen.kind, screen.heading),
                                      overflows=True)
            return render_character_screen(
                screen, self.capabilities, glyphs=self.glyphs,
                page=int(elapsed // PAGE_SECONDS) % pages,
                scroll_offset=int(elapsed * MENU_SCROLL_CELLS_PER_SECOND) % 96)
        rows = [row.ljust(self.columns)[:self.columns] for row in rows]
        rows += [' ' * self.columns] * (self.rows - len(rows))
        frame = CharacterFrame(tuple(rows[:self.rows]))
        validate_frame(self.capabilities, frame)
        return frame

    def _centered_system_text(self, screen):
        """Start and shutdown texts centered, if they fit without turning pages.

        A trailing ellipsis is left out when only that keeps the text on one page.
        """
        if screen.kind != 'notice' or screen.screen_name != 'system' or not screen.message:
            return None
        message = screen.message.strip()
        for candidate in (message, message.rstrip('…').rstrip('.').rstrip()):
            lines = [line for line in _page_lines(candidate, self.columns, self.glyphs) if line]
            if len(lines) <= self.rows and all(len(line) <= self.columns for line in lines):
                top = (self.rows - len(lines)) // 2
                return [''] * top + [line.center(self.columns) for line in lines]
        return None

    def _label_above_value(self, screen, elapsed, live):
        """Read-only pairs with the label above its value (About).

        "Label: value" does not fit a character row; 16x2 shows one pair,
        20x4 two, and the next ones follow every PAGE_SECONDS.
        """
        pairs = [(self._text(screen_item.label), self._text(screen_item.value))
                 for screen_item in screen.items]
        if not pairs:
            return [self._text(screen.heading)]
        per_screen = max(1, self.rows // 2)
        screens = -(-len(pairs) // per_screen)
        if live and screens > 1:
            MARQUEE_CLOCK.elapsed(('character-about', screen.heading, screen.status),
                                  overflows=True)
        start = (int(elapsed // PAGE_SECONDS) % screens) * per_screen
        rows = []
        for row, (label, value) in enumerate(pairs[start:start + per_screen]):
            rows.append(label[:self.columns])
            width = self.columns - 1
            moving = (MARQUEE_CLOCK.elapsed(('character-about', row, value),
                                            overflows=len(value) > width)
                      if live else elapsed)
            rows.append(' ' + scrolling_window(value, width, moving))
        return rows

    def _has_long_text(self, screen):
        return any(len(self._text(screen_item.label)) > self.columns - 2
                   for screen_item in screen.items)

    def _scrolling(self, row, text, elapsed):
        """One row; ``elapsed=None`` times it on the shared marquee clock."""
        if elapsed is None:
            elapsed = MARQUEE_CLOCK.elapsed(('character-row', row, text),
                                            overflows=len(text) > self.columns)
        return scrolling_window(text, self.columns, elapsed)

    def _player(self, screen, elapsed):
        values = {screen_item.key: screen_item.value for screen_item in screen.items}
        state = values.get('playback') or 'stopped'
        track = values.get('track')
        if track:
            track = '/'.join(part.zfill(2) for part in track.split('/'))
        header = self._symbol(state) + (' ' + track if track else '')
        current, total = values.get('elapsed_seconds'), values.get('duration_seconds')
        times = ''
        if state != 'stopped' and current is not None:
            current = int(current)
            if current < 0:
                raise ValueError('playback times cannot be negative')
            times = _clock(current)
            if self.rows >= 4 and total is not None:
                times += '/' + _clock(int(total))
        title = self._text(title_for_status(values, self.language))
        artist = self._text(values.get('track_artist') or values.get('artist'))
        speaker = self._text(values.get('speaker'))
        if self.rows >= 4:
            return [left_and_right(header, times, self.columns),
                    self._scrolling(1, title, elapsed),
                    self._scrolling(2, artist, elapsed),
                    self._scrolling(3, speaker, elapsed)]
        # 16x2: title and artist as one line, so nothing waits for a page.
        line = title + (' - ' + artist if artist else '')
        return [left_and_right(header, times, self.columns),
                self._scrolling(1, line, elapsed)]

    def _volume(self, screen):
        level = volume_level(screen)
        label = self._text(screen.items[0].label if screen.items else screen.heading)
        bar_symbol = '█' if '█' in self.glyphs else '#'
        filled = round(self.columns * level / 100)
        return [left_and_right(label, str(level), self.columns),
                (bar_symbol * filled).ljust(self.columns, '-' if bar_symbol == '#' else ' ')]


def character_frame_image(frame, *, custom_characters=None, scale=3):
    """A picture of a CharacterFrame as the LCD shows it (snapshots, previews).

    ``custom_characters`` maps characters to 5x8 dot rows; others are drawn
    with a monospaced font.
    """
    from PIL import Image, ImageDraw, ImageFont
    if custom_characters is None:
        from sonoscdplayer.hardware.displays.hd44780 import CUSTOM_CHARACTERS
        custom_characters = dict(CUSTOM_CHARACTERS)
        custom_characters.update({'■': (0x1F,) * 8, '█': (0x1F,) * 8})
    cell_width, cell_height, border = 6 * scale, 9 * scale, 4 * scale
    columns = max(len(line) for line in frame.lines)
    image = Image.new('RGB', (2 * border + columns * cell_width,
                              2 * border + len(frame.lines) * cell_height), (34, 66, 170))
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype('DejaVuSansMono.ttf', 7 * scale)
    except OSError:
        font = ImageFont.load_default()
    for row, line in enumerate(frame.lines):
        for column, character in enumerate(line):
            x = border + column * cell_width
            y = border + row * cell_height
            draw.rectangle((x, y, x + 5 * scale - 1, y + 8 * scale - 1), fill=(44, 82, 196))
            if character in custom_characters:
                for dot_row, bits in enumerate(custom_characters[character]):
                    for dot in range(5):
                        if bits & (0x10 >> dot):
                            draw.rectangle((x + dot * scale, y + dot_row * scale,
                                            x + (dot + 1) * scale - 1,
                                            y + (dot_row + 1) * scale - 1),
                                           fill=(235, 240, 255))
            elif character != ' ':
                draw.text((x + 5 * scale / 2, y + 7 * scale / 2), character, font=font,
                          fill=(235, 240, 255), anchor='mm')
    return image
