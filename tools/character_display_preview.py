#!/usr/bin/env python3
"""Preview of the character LCDs (16x2 and 20x4) with example data.

    python3 tools/character_display_preview.py                  # character-lcd.png
    python3 tools/character_display_preview.py --language de -o lcd.png

Left 16x2, right 20x4: player status (playing, paused, stopped), main
menu, power menu, volume and the start text, drawn as the LCD shows them
(umlauts and symbols from the LCD's own character memory). Example data
only; does not touch the display or the player.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from PIL import Image  # noqa: E402

GAP = 12
PAGE_BACKGROUND = '#1E2226'


def example_screens(language):
    from sonoscdplayer.ui.screens.semantic_screen import ScreenItem, SemanticScreen
    from sonoscdplayer.ui.screens.semantic_views import (navigation_screen, power_menu_screen,
                                                         system_screen, volume_screen)

    def player(state):
        items = [ScreenItem('album', 'album', value='Example Album'),
                 ScreenItem('artist', 'artist', value='Example Artist'),
                 ScreenItem('track_title', 'title', value='A New Day'),
                 ScreenItem('track', 'track_number', value='3/12'),
                 ScreenItem('speaker', 'speaker', value='Living Room'),
                 ScreenItem('playback', 'playback', value=state)]
        if state != 'stopped':
            items += [ScreenItem('elapsed_seconds', 'elapsed', value='83'),
                      ScreenItem('duration_seconds', 'duration', value='245')]
        return SemanticScreen('playback', items=tuple(items))

    return [player('playing'), player('paused'), player('stopped'),
            navigation_screen('main', 1, language=language),
            power_menu_screen(1, language=language), volume_screen(35, language=language),
            system_screen('start', language=language)]


def page(language='en'):
    """The preview page as a PIL image."""
    from sonoscdplayer.ui.displays.semantic_frames import renderer_for_layout
    from sonoscdplayer.ui.renderers.character_lcd import character_frame_image
    columns = []
    for layout in ('character_16x2', 'character_20x4'):
        renderer = renderer_for_layout(layout)
        renderer.language = language
        columns.append([character_frame_image(renderer.render(screen, elapsed=0))
                        for screen in example_screens(language)])
    widths = [max(picture.width for picture in column) for column in columns]
    heights = [max(left.height, right.height) for left, right in zip(*columns, strict=True)]
    sheet = Image.new('RGB', (GAP + sum(width + GAP for width in widths),
                              GAP + sum(height + GAP for height in heights)), PAGE_BACKGROUND)
    y = GAP
    for row, height in enumerate(heights):
        x = GAP
        for column, width in zip(columns, widths, strict=True):
            sheet.paste(column[row], (x, y))
            x += width + GAP
        y += height + GAP
    return sheet


def main(argv=None):
    parser = argparse.ArgumentParser(description='Preview of the character LCDs.')
    parser.add_argument('-o', '--output', type=Path, default=Path('character-lcd.png'))
    parser.add_argument('--language', choices=('en', 'de'), default='en')
    args = parser.parse_args(argv)
    page(args.language).save(args.output)
    print(args.output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
