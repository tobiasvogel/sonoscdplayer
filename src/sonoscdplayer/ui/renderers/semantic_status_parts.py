"""Parts shared by the semantic renderers for small displays (SH1107, ST7735S).

Language-independent symbols for the playback state and the kind of notice,
the localized title fallback and line wrapping for notice texts.
"""
from __future__ import annotations

from sonoscdplayer.ui.i18n import Translator
from sonoscdplayer.ui.renderers.oled_128 import wrap_lines

# Shown in front of a notice; the colors come from the theme where there is one.
NOTICE_SYMBOLS = {'info': 'ℹ', 'success': '✓', 'warning': '⚠', 'error': '⚠'}


# Views of kind "idle" that show the player status; every other idle view
# (volume, network status, Wi-Fi setup) is its own screen.
PLAYER_STATUS_VIEWS = ('', 'idle', 'playback')


def is_player_status(screen):
    """True for the player status (CD, track, title), not volume or network screens."""
    return screen.kind in ('playback', 'idle') and screen.screen_name in PLAYER_STATUS_VIEWS


def information_rows(screen):
    """``[(label, value or None)]`` of a read-only screen (network status, Wi-Fi setup).

    Wi-Fi setup rows already read "SSID: value"; those come with value None.
    """
    rows = []
    for screen_item in screen.items:
        if screen_item.value is None or screen_item.label.endswith(screen_item.value):
            rows.append((screen_item.label, None))
        else:
            rows.append((screen_item.label, screen_item.value))
    return rows


def volume_level(screen):
    """Volume 0..100 of the volume screen."""
    screen_item = screen.items[0] if screen.items else None
    level = (int(screen_item.value)
             if screen_item is not None and screen_item.value is not None else 0)
    if not 0 <= level <= 100:
        raise ValueError('volume must be 0..100')
    return level


def title_for_status(values, language):
    """Track title, else "Track 3" (localized), else "No disc"."""
    if values.get('track_title'):
        return values['track_title']
    track = values.get('track')
    if track:
        return Translator(language).translate('label.track', number=str(track).split('/')[0])
    return Translator(language).translate('header.no_disc')


def draw_playback_symbol(draw, box, state, fill):
    """Play triangle, pause bars or stop square inside ``box`` = (x, y, size)."""
    x, y, size = box
    if state == 'playing':
        draw.polygon(((x, y), (x, y + size - 1), (x + size - 1, y + (size - 1) // 2)), fill=fill)
    elif state == 'paused':
        bar = max(2, size // 3)
        draw.rectangle((x, y, x + bar - 1, y + size - 1), fill=fill)
        draw.rectangle((x + size - bar, y, x + size - 1, y + size - 1), fill=fill)
    else:
        draw.rectangle((x + 1, y + 1, x + size - 2, y + size - 2), fill=fill)


def notice_lines(message, face, width, max_lines):
    """The notice text wrapped to ``width`` pixels; its own line breaks are kept."""
    lines = []
    for paragraph in str(message or '').split('\n'):
        if not paragraph.strip():
            continue
        room = max_lines - len(lines)
        if room <= 0:
            break
        lines.extend(wrap_lines(paragraph, face, width, max_lines=room))
    return lines
