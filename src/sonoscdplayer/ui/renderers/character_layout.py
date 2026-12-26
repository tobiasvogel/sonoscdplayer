"""Pure character-cell layout for semantic screens.

Layout is deterministic and read-only. Encoder events, menu intents and
authorization remain owned by the existing UI/controller code. No Pillow,
GPIO, Sonos, backend access or network calls.
"""
from __future__ import annotations

import unicodedata

from sonoscdplayer.ui.displays.backend import CharacterFrame, validate_frame
from sonoscdplayer.ui.displays.capabilities import DisplayCapabilities
from sonoscdplayer.ui.screens.semantic_screen import SemanticScreen, ScreenItem

# Portable ASCII fallback. A future concrete driver may implement its own
# native CGROM mapping; never emit unspecified Unicode glyphs to the backend.
_REPLACEMENTS = {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae",
                 "Ö": "Oe", "Ü": "Ue", "ß": "ss", "€": "EUR",
                 "→": ">", "←": "<", "✓": "*", "✕": "x",
                 "⌫": "<", "␣": "_", "…": "...", "–": "-", "—": "-",
                 "·": "-", "°": ""}


NO_EXTRA_GLYPHS = frozenset()


def portable_text(value: str, glyphs: frozenset = NO_EXTRA_GLYPHS) -> str:
    """Map Unicode to visible ASCII, never transmit control characters.

    ``glyphs`` are characters the display can show itself (for example
    umlauts a driver puts into its own character memory); they are kept.
    """
    if not isinstance(value, str):
        raise TypeError("expected text")
    folded_text = []
    for char in value:
        if char in glyphs:
            folded_text.append(char)
        elif char in _REPLACEMENTS:
            folded_text.append(_REPLACEMENTS[char])
        elif char in "\n\r\t" or unicodedata.category(char).startswith("C"):
            folded_text.append(" ")
        elif 32 <= ord(char) <= 126:
            folded_text.append(char)
        else:
            folded = unicodedata.normalize("NFKD", char)
            ascii_part = "".join(character for character in folded if 32 <= ord(character) <= 126)
            folded_text.append(ascii_part or "?")
    return "".join(folded_text)


def _fit(text: str, width: int, *, offset: int = 0,
         glyphs: frozenset = NO_EXTRA_GLYPHS) -> str:
    """Render a horizontal window. Offset is a cell offset, not elapsed time."""
    value = portable_text(text, glyphs)
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a nonnegative integer")
    if len(value) <= width:
        return value.ljust(width)
    # A caller can cycle offset based on focus age; no hidden mutable timers.
    start = min(offset, len(value) - width)
    return value[start:start + width].ljust(width)


def _page_lines(message: str, width: int,
                glyphs: frozenset = NO_EXTRA_GLYPHS) -> list[str]:
    """Word-aware wrap, preserving deliberate newlines and long tokens."""
    result = []
    for message_line in message.split("\n"):
        message_line = portable_text(message_line, glyphs)
        if not message_line:
            result.append("")
            continue
        words = message_line.split(" ")
        current = ""
        for word in words:
            if not word:
                continue
            while len(word) > width:
                if current:
                    result.append(current)
                    current = ""
                result.append(word[:width])
                word = word[width:]
            if word:
                trial = word if not current else current + " " + word
                if len(trial) > width:
                    result.append(current)
                    current = word
                else:
                    current = trial
        result.append(current)
    return result or [""]


def _menu_line(screen_item: ScreenItem, width: int, *, offset: int,
               glyphs: frozenset = NO_EXTRA_GLYPHS) -> str:
    # Distinct markers preserve independent focus and checkbox selection.
    # '>*' = focused and selected, '> ' = focused only, ' *' = selected.
    prefix = (">" if screen_item.focused else " ") + ("*" if screen_item.selected else " ")
    label = (screen_item.label if screen_item.value is None
             else f"{screen_item.label}: {screen_item.value}")
    if not screen_item.enabled:
        prefix = ("!" if screen_item.focused else "-") + prefix[1]
    return prefix + _fit(label, width - 2, offset=offset, glyphs=glyphs)


def _menu_rows(screen: SemanticScreen, width: int, height: int,
               *, offset: int, glyphs: frozenset = NO_EXTRA_GLYPHS) -> tuple[str, ...]:
    items = screen.items
    if not items:
        return tuple([_fit(screen.heading, width, glyphs=glyphs)]
                     + [" " * width] * (height - 1))
    # 16x2: both rows are actionable; 20x4: title + three actionable rows.
    heading_rows = 1 if height >= 3 and screen.heading else 0
    capacity = height - heading_rows
    focus = next((i for i, screen_item in enumerate(items) if screen_item.focused), 0)
    start = max(0, min(focus - capacity + 1, len(items) - capacity))
    visible = items[start:start + capacity]
    lines = [_fit(screen.heading, width, glyphs=glyphs)] if heading_rows else []
    lines += [_menu_line(screen_item, width, offset=offset if screen_item.focused else 0,
                         glyphs=glyphs)
              for screen_item in visible]
    return tuple((lines + [" " * width] * height)[:height])


def _information_rows(screen: SemanticScreen, width: int, height: int, *,
                      page: int, offset: int,
                      glyphs: frozenset = NO_EXTRA_GLYPHS) -> tuple[str, ...]:
    fields = [f"{screen_item.label}: {screen_item.value}" if screen_item.value is not None
              else screen_item.label
              for screen_item in screen.items]
    if not fields:
        fields = [screen.heading or screen.kind]
    # Every field is reachable via a page parameter; no silent loss of fields.
    if type(page) is not int or page < 0:
        raise ValueError("page must be nonnegative")
    start = min(page * height, max(0, len(fields) - 1))
    lines = [_fit(value, width, offset=offset, glyphs=glyphs)
             for value in fields[start:start + height]]
    return tuple((lines + [" " * width] * height)[:height])


def _notice_text(screen: SemanticScreen) -> str:
    """Notice text; a notice's footer (how to close it) is appended."""
    message = screen.message or ""
    if screen.kind == "notice" and screen.footer:
        message += "\n" + screen.footer
    return message


def _shows_notice(screen: SemanticScreen) -> bool:
    """A notice, or a menu with feedback: too small for list plus status line."""
    return screen.kind == "notice" or (screen.kind == "menu" and bool(screen.message))


def _notice_rows(screen: SemanticScreen, width: int, height: int, *,
                 page: int, glyphs: frozenset = NO_EXTRA_GLYPHS) -> tuple[str, ...]:
    lines = _page_lines(_notice_text(screen), width, glyphs)
    if type(page) is not int or page < 0:
        raise ValueError("page must be nonnegative")
    start = min(page * height, max(0, len(lines) - height))
    visible = lines[start:start + height]
    return tuple(([_fit(line, width, glyphs=glyphs) for line in visible]
                  + [" " * width] * height)[:height])



def character_page_count(screen: SemanticScreen,
                         capabilities: DisplayCapabilities,
                         glyphs: frozenset = NO_EXTRA_GLYPHS) -> int:
    """Count non-menu pages for a caller-driven, read-only carousel.

    Menu pages are driven by the controller's focus, not a second navigation
    state. A notice may use automatic page cycling because it consumes normal
    encoder input under the existing NoticeTiming policy.
    """
    if not isinstance(screen, SemanticScreen):
        raise TypeError("expected SemanticScreen")
    if not isinstance(capabilities, DisplayCapabilities) or capabilities.kind != "character":
        raise ValueError("character capabilities required")
    if _shows_notice(screen):
        lines = _page_lines(_notice_text(screen), capabilities.columns, glyphs)
    elif screen.kind == "menu":
        return 1
    else:
        lines = [screen_item for screen_item in screen.items] or [screen.heading]
    return max(1, (len(lines) + capabilities.rows - 1) // capabilities.rows)

def render_character_screen(screen: SemanticScreen,
                            capabilities: DisplayCapabilities,
                            *, page: int = 0, scroll_offset: int = 0,
                            glyphs: frozenset = NO_EXTRA_GLYPHS) -> CharacterFrame:
    """Convert an immutable screen to a validated, exact-size character frame.

    page is for read-only notice and metadata pagination. Menu focus is owned
    by the existing controller, never advanced or confirmed by this renderer.
    """
    if not isinstance(screen, SemanticScreen):
        raise TypeError("expected SemanticScreen")
    if not isinstance(capabilities, DisplayCapabilities) or capabilities.kind != "character":
        raise ValueError("a character display is required")
    width, height = capabilities.columns, capabilities.rows
    if width < 3:
        raise ValueError("character menu needs at least three columns")
    if type(scroll_offset) is not int or scroll_offset < 0:
        raise ValueError("scroll_offset must be nonnegative")
    if type(page) is not int or page < 0:
        raise ValueError("page must be nonnegative")
    if _shows_notice(screen):
        rows = _notice_rows(screen, width, height, page=page, glyphs=glyphs)
    elif screen.kind == "menu":
        rows = _menu_rows(screen, width, height, offset=scroll_offset, glyphs=glyphs)
    else:
        rows = _information_rows(screen, width, height, page=page, offset=scroll_offset,
                                 glyphs=glyphs)
    frame = CharacterFrame(rows)
    validate_frame(capabilities, frame)
    return frame
