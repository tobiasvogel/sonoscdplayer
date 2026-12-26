"""Read-only TOML configuration and explicit language preference.

No os locale detection. UI never writes configuration in this milestone.
A future settings writer must be explicitly enabled and atomically persist.
"""
from dataclasses import dataclass
import tomllib
import logging
from sonoscdplayer.ui.i18n import available_languages
from sonoscdplayer.ui.menu.text_input import DEFAULT_EXTRA_CHARACTERS, clean_extra_characters

# The UI TOML is optional: without a file at the standard location
# (config_paths.ui_config()) the built-in defaults below apply.
DEFAULT_CONFIG = None

@dataclass(frozen=True)
class UIConfig:
    """The ``[ui]`` settings: menu language, cover mode, text rasterization, input characters, theme."""
    language: str = 'de'
    cover_mode: str = 'auto'
    # Characters offered in addition to ASCII when typing names;
    # passwords stay ASCII.
    extra_characters: str = DEFAULT_EXTRA_CHARACTERS
    use_antialiasing: bool = False
    # Name of the display theme (themes/<name>.toml); see renderers/theme.py.
    theme: str = 'default'

    def __post_init__(self):
        if type(self.use_antialiasing) is not bool:
            raise ValueError('use_antialiasing must be a boolean')
        if self.language not in available_languages():
            raise ValueError('unsupported UI language')
        if self.cover_mode not in ('auto', 'on', 'off'):
            raise ValueError('unsupported cover mode')
        object.__setattr__(self, 'extra_characters',
                           clean_extra_characters(self.extra_characters))


def load_ui_config(path=DEFAULT_CONFIG):
    """Read ui.toml (default: the installed one); missing file or keys give the defaults.

    Raises:
        ValueError: an invalid value.
    """
    if path is None:
        from sonoscdplayer.system import config_paths
        path = config_paths.ui_config()
    try:
        with open(path, 'rb') as config_file:
            config_document = tomllib.load(config_file)
    except FileNotFoundError:
        logging.info('No UI configuration at %s; using built-in UI defaults', path)
        return UIConfig()
    ui_section = config_document.get('ui', {})
    if not isinstance(ui_section, dict):
        raise ValueError('invalid [ui] configuration')
    cover = ui_section.get('cover', {})
    if not isinstance(cover, dict):
        raise ValueError('invalid [ui.cover] configuration')
    text_input = ui_section.get('text_input', {})
    if not isinstance(text_input, dict):
        raise ValueError('invalid [ui.text_input] configuration')
    extra = text_input.get('extra_characters', DEFAULT_EXTRA_CHARACTERS)
    language = ui_section.get('language', 'de')
    if language not in available_languages():
        logging.warning('Unsupported UI language in configuration; using English fallback')
        language = 'en'
    from sonoscdplayer.ui.renderers.theme import DEFAULT_NAME, valid_name
    theme = ui_section.get('theme', DEFAULT_NAME)
    if not valid_name(theme):
        logging.warning('Invalid display theme name in configuration; using the default theme')
        theme = DEFAULT_NAME
    return UIConfig(language=language, cover_mode=cover.get('mode', 'auto'),
                    extra_characters=extra,
                    use_antialiasing=ui_section.get('use_antialiasing', False),
                    theme=theme)
