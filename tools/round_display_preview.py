#!/usr/bin/env python3
"""Preview of the round 240x240 display (GC9A01) with example data.

    python3 tools/round_display_preview.py                       # round-display.png
    python3 tools/round_display_preview.py --language de -o rund.png
    python3 tools/round_display_preview.py --theme blue

Draws the player status (playing, paused, stopped), the main, speaker and
power menus, the volume, a success and a warning notice, and below them the
start and shutdown screens, each cut to the circle as the panel shows it.
Example data and a drawn example cover only; does not touch the display or
the player.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from PIL import Image, ImageDraw  # noqa: E402

SIDE = 240
GAP = 20
COLUMNS = 3
PAGE_BACKGROUND = '#1E2226'


def example_cover(path):
    """A plain drawn cover (rings on dark red), so no real artwork is needed."""
    image = Image.new('RGB', (300, 300), '#7A1E3A')
    draw = ImageDraw.Draw(image)
    for radius in range(60, 210, 15):
        draw.ellipse((150 - radius, 150 - radius, 150 + radius, 150 + radius),
                     outline='#E8A0B8', width=3)
    image.save(path)


def example_screens(language, cover_path):
    from sonoscdplayer.ui.i18n import Translator
    from sonoscdplayer.ui.screens.semantic_screen import ScreenItem, SemanticScreen
    from sonoscdplayer.ui.screens.semantic_views import (navigation_screen, power_menu_screen,
                                                         volume_screen)
    translate = Translator(language).translate

    def player(state):
        items = [ScreenItem('album', 'album', value='Example Album'),
                 ScreenItem('artist', 'artist', value='Various Artists'),
                 ScreenItem('track_title', 'track', value='A New Day'),
                 ScreenItem('track', 'track_number', value='1/16'),
                 ScreenItem('speaker', 'speaker', value='Living Room'),
                 ScreenItem('playback', 'playback', value=state),
                 ScreenItem('cover', 'cover', value=str(cover_path))]
        if state != 'stopped':
            items += [ScreenItem('elapsed_seconds', 'elapsed', value='83'),
                      ScreenItem('duration_seconds', 'duration', value='245')]
        return SemanticScreen('playback', items=tuple(items))

    speakers = SemanticScreen(
        'menu', screen_name='targets', heading=translate('menu.targets'),
        subheading=translate('status.targets', selected=2, total=3), footer=translate('footer.mark'),
        items=(ScreenItem('living', 'Living Room', selected=True, intent='toggle_target'),
               ScreenItem('kitchen', 'Kitchen', selected=True, focused=True,
                          intent='toggle_target'),
               ScreenItem('office', 'Office', intent='toggle_target'),
               ScreenItem('menu.review', translate('menu.review'), intent='review_target'),
               ScreenItem('menu.back', translate('menu.back'), intent='back')))
    return [player('playing'), player('paused'), player('stopped'),
            navigation_screen('main', 0, language=language), speakers,
            power_menu_screen(1, language=language), volume_screen(35, language=language),
            SemanticScreen('notice', heading=translate('menu.targets'),
                           message=translate('status.target_accepted'), severity='success'),
            SemanticScreen('notice', message=translate('status.scan_none'), severity='warning',
                           footer=translate('notice.dismiss_hint'))]


def page(language='en', theme=None):
    """The preview page as a PIL image."""
    from sonoscdplayer.hardware.displays.pins import DisplayPins
    from sonoscdplayer.ui.displays.system_screen_frames import system_screen_image
    from sonoscdplayer.ui.renderers.round_240 import RoundRenderer
    renderer = RoundRenderer(language=language, theme=theme)
    pins = DisplayPins(controller='gc9a01', backlight_pin=9)
    with tempfile.TemporaryDirectory() as folder:
        cover = Path(folder) / 'cover.png'
        example_cover(cover)
        pictures = [renderer.render(screen) for screen in example_screens(language, cover)]
    pictures += [system_screen_image(name, language, pins) for name in ('start', 'wait', 'safe')]
    rows = (len(pictures) + COLUMNS - 1) // COLUMNS
    sheet = Image.new('RGB', (GAP + COLUMNS * (SIDE + GAP), GAP + rows * (SIDE + GAP)),
                      PAGE_BACKGROUND)
    circle = Image.new('L', (SIDE, SIDE), 0)
    ImageDraw.Draw(circle).ellipse((0, 0, SIDE - 1, SIDE - 1), fill=255)
    for index, picture in enumerate(pictures):
        sheet.paste(picture, (GAP + (index % COLUMNS) * (SIDE + GAP),
                              GAP + (index // COLUMNS) * (SIDE + GAP)), circle)
    return sheet


def main(argv=None):
    parser = argparse.ArgumentParser(description='Preview of the round 240x240 display.')
    parser.add_argument('-o', '--output', type=Path, default=Path('round-display.png'))
    parser.add_argument('--language', choices=('en', 'de'), default='en')
    parser.add_argument('--theme', help='theme name (default: the built-in default theme)')
    args = parser.parse_args(argv)
    from sonoscdplayer.ui.renderers import theme as themes
    theme = themes.load_theme(args.theme) if args.theme else themes.load_theme()
    page(args.language, theme).save(args.output)
    print(args.output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
