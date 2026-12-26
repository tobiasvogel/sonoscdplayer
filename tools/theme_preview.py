#!/usr/bin/env python3
"""Standard preview of display themes, to compare them.

    python3 tools/theme_preview.py                 # the theme set in ui.toml
    python3 tools/theme_preview.py blue            # theme-blue.png
    python3 tools/theme_preview.py --all -d previews
    python3 tools/theme_preview.py ~/mine.toml -o mine.png

Each theme becomes one page with the same layout and example data: its
colors, eight screens as a color display shows them and the same screens as
the grayscale SSD1327 shows them (English by default). Roles that come out
nearly the same gray are noted on the page and printed as warnings.
Does not touch the display or the player.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from sonoscdplayer.ui.renderers import theme as themes  # noqa: E402
from sonoscdplayer.ui.theme_preview import sheet  # noqa: E402


def resolve(value):
    """``(key, display name, Theme)`` for a theme name or a .toml file."""
    if value.endswith('.toml') or '/' in value:
        path = Path(value).expanduser()
        return path.stem, themes.display_name(path), themes.load_theme_file(path)
    path = themes.theme_file(value)
    if path is None:
        raise ValueError(f'theme {value!r} not found; available: '
                         + ', '.join(sorted(themes.available_themes())))
    return value, themes.display_name(path), themes.load_theme(value)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Standard preview of display themes.')
    parser.add_argument('themes', nargs='*', metavar='THEME',
                        help='theme names or .toml files (default: the one set in ui.toml)')
    parser.add_argument('--all', action='store_true', help='every built-in and own theme')
    parser.add_argument('-d', '--dir', type=Path, default=Path('.'),
                        help='folder for theme-<name>.png (default: here)')
    parser.add_argument('-o', '--output', type=Path, help='file name, for a single theme')
    parser.add_argument('--language', choices=('en', 'de'), default='en')
    parser.add_argument('--scale', type=int, choices=range(1, 5), default=2, metavar='1..4')
    args = parser.parse_args(argv)
    names = list(args.themes)
    if args.all:
        names += [name for name in sorted(themes.available_themes()) if name not in names]
    if not names:
        from sonoscdplayer.ui.config import load_ui_config
        names = [load_ui_config().theme]
    if args.output and len(names) != 1:
        parser.error('--output needs exactly one theme; use --dir for several')
    try:
        chosen = [resolve(name) for name in names]
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    args.dir.mkdir(parents=True, exist_ok=True)
    for key, title, theme in chosen:
        output = args.output or args.dir / f'theme-{key}.png'
        sheet(theme, title=title, key=key, language=args.language, scale=args.scale).save(output)
        print(f'Saved {output}')
        for first_role, second_role, first_step, second_step in themes.gray_conflicts(theme):
            print(f'Warning ({key}): {first_role} and {second_role} are almost the same gray '
                  'on SSD1327 '
                  f'({first_step} and {second_step} of 15); text may be hard to read there.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
