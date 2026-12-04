#!/usr/bin/env python3
"""Render offline display change instructions as PNGs; no hardware access."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from sonoscdplayer.ui.i18n import available_languages
from sonoscdplayer.ui.renderers.oled_128_display_change import PHASES, render_display_change


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--language', choices=available_languages(), default='de')
    args = parser.parse_args(argv)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for phase in PHASES:
        for color, label in ((True, 'color'), (False, 'gray')):
            render_display_change(phase, color=color, language=args.language).save(
                args.output_dir / f'{label}-{phase}.png')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
