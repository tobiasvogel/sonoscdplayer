"""Localized full-screen system messages (start, shutdown, restart).

Each screen combines the icon from an artwork PNG in ``src/sonoscdplayer/assets/screens`` (upper part)
with a localized status text, centered with side margins in the bundled font
Encode Sans Semi Condensed (SIL OFL 1.1, ``src/sonoscdplayer/assets/fonts``).

Used at runtime for the OLED start screen and at build time for the shutdown
frames of the C programs (``tools/build_shutdown_renderer.py``).
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from sonoscdplayer.system.package_paths import FONTS, SCREEN_IMAGES

DATA_DIR = SCREEN_IMAGES
TEXT_FONT = FONTS / 'EncodeSansSemiCondensed-Medium.ttf'

SCREEN = 128
ICON_BOTTOM = 72        # artwork rows above this hold the icon, below the old text
TEXT_TOP = 76
TEXT_BOTTOM = 122
TEXT_MARGIN = 8         # free columns left and right of every text line
TEXT_SIZES = (12, 11, 10)
LINE_GAP = 3
MAX_LINES = 2

# Screen name -> (artwork PNG, translation key, append progress ellipsis)
SCREENS = {
    'start': ('start_screen.png', 'system.starting', True),
    'wait': ('shutdown_screen.png', 'system.shutting_down', True),
    'transition': ('shutdown_screen.png', 'system.shutting_down', True),
    'reboot': ('reboot_screen.png', 'system.restarting', True),
    'final': ('pleasewait_screen.png', 'system.please_wait', False),
    'safe': ('safetounplug_screen.png', 'system.safe_to_unplug', False),
}

# Set by tools/display_switch.py after a display switch. /run is emptied at
# every start, so the switch screen appears at most once: at the next
# shutdown, still on the old display. The C shutdown programs (built for the
# new display) draw nothing while it exists.
DISPLAY_SWITCH_MARKER = Path('/run/sonoscdplayer-display-switch')
SWITCH_TITLE_SIZE = 12
SWITCH_TEXT_SIZES = (11, 10)
SWITCH_TEXT_TOP = 24


def display_switch_pending(marker=None):
    """True between a display switch and the next start."""
    try:
        return Path(marker or DISPLAY_SWITCH_MARKER).is_file()
    except OSError:
        return False


def load_artwork(path, *, grayscale=True):
    """Load a system screen image and check its size."""
    with Image.open(path) as source:
        source.load()
        if not 0 < source.width <= 4096 or not 0 < source.height <= 4096:
            raise ValueError('invalid source image dimensions')
        rgba = source.convert('RGBA')
    backdrop = Image.new('RGBA', rgba.size, (0, 0, 0, 255))
    mode = 'L' if grayscale else 'RGB'
    artwork = Image.alpha_composite(backdrop, rgba).convert(mode)
    fitted = ImageOps.contain(artwork, (SCREEN, SCREEN), method=Image.Resampling.LANCZOS)
    canvas = Image.new(mode, (SCREEN, SCREEN), 0)
    canvas.paste(fitted, ((SCREEN - fitted.width) // 2, (SCREEN - fitted.height) // 2))
    return canvas


def _wrap(text, fnt, width):
    lines, current = [], ''
    for word in text.split():
        candidate = word if not current else current + ' ' + word
        if fnt.getlength(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = word
    if current:
        lines.append(current)
    return lines


def layout_text(text):
    """Return (font, lines) that fit the text area with side margins."""
    width = SCREEN - 2 * TEXT_MARGIN
    for size in TEXT_SIZES:
        fnt = ImageFont.truetype(str(TEXT_FONT), size)
        lines = _wrap(text, fnt, width)
        if len(lines) > MAX_LINES:
            continue
        if any(fnt.getbbox(line)[2] - fnt.getbbox(line)[0] > width for line in lines):
            continue
        return fnt, lines
    raise ValueError('system screen text does not fit the display: ' + text)


def compose_image(artwork, text, *, grayscale=True):
    """128x128 artwork and centered text; preserve RGB for color outputs."""
    image = load_artwork(artwork, grayscale=grayscale)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, ICON_BOTTOM, SCREEN - 1, SCREEN - 1), fill=0)
    fnt, lines = layout_text(text)
    ascent, descent = fnt.getmetrics()
    line_height = ascent + descent
    block = len(lines) * line_height + (len(lines) - 1) * LINE_GAP
    y = TEXT_TOP + max(0, (TEXT_BOTTOM - TEXT_TOP - block) // 2)
    for line in lines:
        left, _, right, _ = draw.textbbox((0, 0), line, font=fnt)
        x = (SCREEN - (right - left)) // 2 - left
        draw.text((x, y), line, font=fnt, fill=255 if grayscale else (255, 255, 255))
        y += line_height + LINE_GAP
    return image


def screen_text(name, language):
    """The localized text of a system screen (with ellipsis if it shows progress)."""
    from sonoscdplayer.ui.i18n import Translator
    _, screen_text_key, progress = SCREENS[name]
    text = Translator(language).translate(screen_text_key)
    return text + '…' if progress else text


def compose_wide_image(artwork, text, size, *, grayscale=True):
    """Small icon above, up to two text lines below: for low panels (128x64).

    The icon is the upper part of the 128x128 artwork (above ICON_BOTTOM),
    scaled down; the text uses the full width.
    """
    width, height = size
    mode = 'L' if grayscale else 'RGB'
    white = 255 if grayscale else (255, 255, 255)
    icon = load_artwork(artwork, grayscale=grayscale).crop((0, 0, SCREEN, ICON_BOTTOM))
    icon = icon.crop(icon.getbbox() or (0, 0, SCREEN, ICON_BOTTOM))
    icon_height = height * 7 // 16
    icon = ImageOps.contain(icon, (width, icon_height), method=Image.Resampling.LANCZOS)
    image = Image.new(mode, size, 0)
    image.paste(icon, ((width - icon.width) // 2, 1))
    top = icon_height + 3
    text_width = width - 4
    for font_size in (12, 11, 10, 9):
        # Whole-pixel glyphs: the panel shows 1-bit pixels (see oled_128.font).
        fnt = ImageFont.truetype(str(TEXT_FONT), font_size, layout_engine=ImageFont.Layout.BASIC)
        lines = _wrap(text, fnt, text_width)
        ascent, descent = fnt.getmetrics()
        line_height = ascent + descent - 1
        if (len(lines) <= 2 and top + len(lines) * line_height <= height
                and all(fnt.getlength(line) <= text_width for line in lines)):
            break
    else:
        raise ValueError('system screen text does not fit the display: ' + text)
    draw = ImageDraw.Draw(image)
    draw.fontmode = '1'
    y = top + (height - top - len(lines) * line_height) // 2
    for line in lines:
        draw.text(((width - fnt.getlength(line)) // 2, y), line, font=fnt, fill=white)
        y += line_height
    return image


ROUND_SIDE = 240
ROUND_ICON_BOX = (112, 96)   # width, height of the icon on the round panel
ROUND_ICON_TOP = 40
ROUND_TEXT_TOP = 150
ROUND_TEXT_WIDTH = 176       # stays inside the circle down to the last text line
ROUND_TEXT_SIZES = (20, 18, 16, 14)


def compose_round_image(artwork, text):
    """Icon in the middle, up to two text lines below: for the round 240x240 panel.

    The icon is the upper part of the 128x128 artwork, enlarged; the text is
    drawn at the panel's size (smooth edges, as the panel shows color).
    """
    icon = load_artwork(artwork, grayscale=False).crop((0, 0, SCREEN, ICON_BOTTOM))
    icon = icon.crop(icon.getbbox() or (0, 0, SCREEN, ICON_BOTTOM))
    icon = ImageOps.contain(icon, ROUND_ICON_BOX, method=Image.Resampling.LANCZOS)
    image = Image.new('RGB', (ROUND_SIDE, ROUND_SIDE), (0, 0, 0))
    image.paste(icon, ((ROUND_SIDE - icon.width) // 2,
                       ROUND_ICON_TOP + (ROUND_ICON_BOX[1] - icon.height) // 2))
    for font_size in ROUND_TEXT_SIZES:
        fnt = ImageFont.truetype(str(TEXT_FONT), font_size)
        lines = _wrap(text, fnt, ROUND_TEXT_WIDTH)
        ascent, descent = fnt.getmetrics()
        line_height = ascent + descent
        if (len(lines) <= MAX_LINES
                and all(fnt.getlength(line) <= ROUND_TEXT_WIDTH for line in lines)):
            break
    else:
        raise ValueError('system screen text does not fit the display: ' + text)
    draw = ImageDraw.Draw(image)
    y = ROUND_TEXT_TOP
    for line in lines:
        draw.text(((ROUND_SIDE - fnt.getlength(line)) // 2, y), line, font=fnt,
                  fill=(255, 255, 255))
        y += line_height
    return image


def screen_image(name, language, artwork=None, *, grayscale=True):
    """Localized system screen; artwork defaults to the standard PNG."""
    if artwork is None:
        artwork = DATA_DIR / SCREENS[name][0]
    return compose_image(artwork, screen_text(name, language), grayscale=grayscale)


def display_switch_image(language, *, grayscale=True):
    """Text-only instruction shown once at the shutdown after a display switch."""
    from sonoscdplayer.ui.i18n import Translator
    translate = Translator(language).translate
    mode = 'L' if grayscale else 'RGB'
    white = 255 if grayscale else (255, 255, 255)
    image = Image.new(mode, (SCREEN, SCREEN), 0)
    draw = ImageDraw.Draw(image)
    width = SCREEN - 2 * TEXT_MARGIN
    title_font = ImageFont.truetype(str(TEXT_FONT), SWITCH_TITLE_SIZE)
    title = translate('system.display_switch.title')
    left, _, right, _ = draw.textbbox((0, 0), title, font=title_font)
    draw.text(((SCREEN - (right - left)) // 2 - left, 3), title, font=title_font, fill=white)
    draw.line((TEXT_MARGIN, 20, SCREEN - 1 - TEXT_MARGIN, 20), fill=white)
    text = translate('system.display_switch.text')
    for size in SWITCH_TEXT_SIZES:
        fnt = ImageFont.truetype(str(TEXT_FONT), size)
        ascent, descent = fnt.getmetrics()
        lines = [line for paragraph in text.split('\n') for line in _wrap(paragraph, fnt, width)]
        height = len(lines) * (ascent + descent + 1)
        if (SWITCH_TEXT_TOP + height <= SCREEN - 2 and
                all(fnt.getlength(line) <= width for line in lines)):
            break
    else:
        raise ValueError('display switch text does not fit the display')
    y = SWITCH_TEXT_TOP
    for line in lines:
        left, _, right, _ = draw.textbbox((0, 0), line, font=fnt)
        draw.text(((SCREEN - (right - left)) // 2 - left, y), line, font=fnt, fill=white)
        y += ascent + descent + 1
    return image
