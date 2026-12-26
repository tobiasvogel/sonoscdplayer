"""Semantic RGB palette; SSD1327 conversion occurs only in the output adapter.

Themes are TOML files with a ``[colors]`` table naming the roles below.
The built-in ones are in ``sonoscdplayer/ui/themes``; a file of the same
name in ``<config dir>/themes`` (normally /etc/sonoscdplayer/themes) takes
precedence and survives program updates. ``[ui] theme`` in ui.toml names
the theme; anything missing or invalid falls back to the default theme.
"""
from dataclasses import dataclass, fields, replace
import logging
from pathlib import Path
import re
import tomllib

BUILTIN_DIR = Path(__file__).resolve().parent.parent / 'themes'
DEFAULT_NAME = 'default'
_NAME = re.compile(r'[A-Za-z0-9_-]{1,40}')
_COLOR = re.compile(r'#[0-9A-Fa-f]{6}')


@dataclass(frozen=True)
class Theme:
    """Colors of the screens; converted to grayscale only for the OLED."""
    background: str = '#000000'
    surface: str = '#171B20'
    primary: str = '#F4F3F0'
    secondary: str = '#A5ADB4'
    muted: str = '#54606B'
    accent: str = '#C6A46A'
    playing: str = '#66C59D'
    warning: str = '#E7AE67'
    selection_text: str = '#101318'

MODERN_HIFI = Theme()
ROLES = tuple(role_field.name for role_field in fields(Theme))

_current = MODERN_HIFI


def current():
    """The theme renderers use when none is given (set once by the display service)."""
    return _current


def use(theme):
    """Make ``theme`` the one renderers created afterwards use by default."""
    global _current
    if not isinstance(theme, Theme):
        raise TypeError('theme must be a Theme')
    _current = theme


def user_dir():
    """Directory of the user's own themes (``<config dir>/themes``)."""
    from sonoscdplayer.system import config_paths
    return config_paths.config_dir() / 'themes'


def valid_name(name):
    """A theme name is a plain file name: letters, digits, ``-`` and ``_``."""
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


def theme_file(name, *, users=None, builtin=BUILTIN_DIR):
    """The file of theme ``name``: the user's own first, then the built-in one."""
    if not valid_name(name):
        return None
    for directory in (user_dir() if users is None else Path(users), Path(builtin)):
        path = directory / f'{name}.toml'
        if path.is_file():
            return path
    return None


def _read(path):
    with open(path, 'rb') as theme_file:
        doc = tomllib.load(theme_file)
    colors = doc.get('colors', {})
    if not isinstance(colors, dict):
        raise ValueError('[colors] must be a table')
    name = doc.get('name')
    return (name if isinstance(name, str) and name.strip() else None), colors


def _apply(base, colors, source):
    values = {}
    for role, value in colors.items():
        if role not in ROLES:
            logging.warning('Theme %s: unknown color role %r ignored', source, role)
        elif isinstance(value, str) and _COLOR.fullmatch(value.strip()):
            values[role] = value.strip().upper()
        else:
            logging.warning('Theme %s: %s=%r is not "#RRGGBB"; using the default',
                            source, role, value)
    return replace(base, **values)


def _default(builtin):
    path = Path(builtin) / f'{DEFAULT_NAME}.toml'
    try:
        return _apply(MODERN_HIFI, _read(path)[1], DEFAULT_NAME)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        logging.warning('Default theme %s unreadable (%s); using built-in colors', path, exc)
        return MODERN_HIFI


def load_theme_file(path, *, builtin=BUILTIN_DIR):
    """The theme in file ``path`` on top of the default theme.

    Raises:
        OSError, ValueError: the file cannot be read or is not a theme.
    """
    path = Path(path)
    try:
        _, colors = _read(path)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f'{path}: {exc}') from exc
    return _apply(_default(builtin), colors, path.name)


def display_name(path):
    """The ``name`` written in a theme file, else the file name without .toml."""
    try:
        title = _read(path)[0]
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        title = None
    return title or Path(path).stem


def load_theme(name=DEFAULT_NAME, *, users=None, builtin=BUILTIN_DIR):
    """The theme ``name``; never raises: problems are logged and fall back.

    Colors missing in the file come from the default theme; an unknown,
    unreadable or invalid theme gives the default theme.
    """
    base = _default(builtin)
    path = theme_file(name, users=users, builtin=builtin)
    if path is None:
        logging.warning('Display theme %r not found; using the default theme', name)
        return base
    try:
        _, colors = _read(path)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        logging.warning('Display theme %s unreadable (%s); using the default theme', path, exc)
        return base
    theme = _apply(base, colors, path.name)
    logging.info('Display theme %r from %s', name, path)
    return theme


def available_themes(*, users=None, builtin=BUILTIN_DIR):
    """``{name: display name}`` of all themes, built-in and the user's own."""
    found = {}
    for directory in (Path(builtin), user_dir() if users is None else Path(users)):
        try:
            paths = sorted(directory.glob('*.toml'))
        except OSError:
            continue
        for path in paths:
            if not valid_name(path.stem):
                continue
            try:
                title = _read(path)[0]
            except (OSError, ValueError, tomllib.TOMLDecodeError):
                continue
            found[path.stem] = title or path.stem
    return found


# Roles drawn on top of each other: they must stay apart on a grayscale panel.
CONTRAST_PAIRS = (('background', 'primary'), ('background', 'secondary'),
                  ('background', 'muted'), ('background', 'accent'),
                  ('background', 'playing'), ('background', 'warning'),
                  ('surface', 'primary'), ('surface', 'secondary'), ('surface', 'muted'),
                  ('accent', 'selection_text'))
MIN_GRAY_STEPS = 3


def gray_level(color):
    """The SSD1327 gray step (0..15) a ``#RRGGBB`` color is shown with."""
    from PIL import Image
    return ssd1327_gray(Image.new('RGB', (1, 1), color)).getpixel((0, 0)) // 17


def gray_conflicts(theme, *, minimum=MIN_GRAY_STEPS):
    """Pairs of roles less than ``minimum`` gray steps apart: ``(a, b, step_a, step_b)``."""
    found = []
    for first_role, second_role in CONTRAST_PAIRS:
        steps = gray_level(getattr(theme, first_role)), gray_level(getattr(theme, second_role))
        if abs(steps[0] - steps[1]) < minimum:
            found.append((first_role, second_role, *steps))
    return found


def ssd1327_gray(rgb_image):
    """Quantize luminance to 16 explicit grayscale values; RGB layout unchanged."""
    return rgb_image.convert('L').point(lambda value: round(value / 17) * 17)
