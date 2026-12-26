"""Web UI translations from the same locale catalogs as the device display.

The device's ui.json menu choice wins over ui.toml. Neither the browser's
Accept-Language header nor the Linux process locale selects the language.
"""
from __future__ import annotations

from pathlib import Path

from sonoscdplayer.ui.config import load_ui_config
from sonoscdplayer.ui.i18n.translator import available_languages, catalog
from sonoscdplayer.ui.language_state import UiState


def active_language(state_dir: str | Path) -> str:
    """Use persisted device-menu language, then configured default (normally de)."""
    try:
        saved = UiState(state_dir, log=lambda *_args: None).language(available_languages())
        if saved:
            return saved
    except (OSError, ValueError, TypeError):
        pass
    try:
        return load_ui_config().language
    except (OSError, ValueError, TypeError):
        return 'de' if 'de' in available_languages() else 'en'


def web_catalog(state_dir: str | Path) -> dict:
    """Serve only web.* keys; English fills gaps in newly installed locales."""
    language = active_language(state_dir)
    strings = {translation_key: value for translation_key, value in catalog('en').items()
               if translation_key.startswith('web.')}
    strings.update({translation_key: value for translation_key, value in catalog(language).items()
                    if translation_key.startswith('web.')})
    return {'ok': True, 'language': language, 'strings': strings}


def web_message(state_dir: str | Path, translation_key: str) -> str:
    """Translate public HTTP errors without exposing internal paths or details."""
    if not translation_key.startswith('web.api.'):
        raise ValueError('invalid web message key')
    translations = web_catalog(state_dir)['strings']
    if translation_key not in translations:
        raise KeyError(translation_key)
    return translations[translation_key]


def metadata_error_message(state_dir: str | Path, value: object) -> str | None:
    """Resolve a player's *known* metadata error code, never raw exception text.

    Old player processes may still return German strings. Such unknown strings
    are deliberately replaced by a generic catalog message, not echoed to LAN.
    """
    if value is None:
        return None
    english = catalog('en')
    translation_key = (value if type(value) is str and value.startswith('metadata.error.')
                       and value in english else 'metadata.error.generic')
    return catalog(active_language(state_dir)).get(translation_key, english[translation_key])


def player_rejection_message(state_dir: str | Path, value: object) -> str | None:
    """Give bounded, translated playback feedback; never publish exception detail."""
    if not isinstance(value, str) or not value:
        return None
    known = {
        'ValueError: no confirmed target': 'web.error.playback.no_target',
        'drive wake unverified; PLAY blocked': 'web.error.playback.drive_wake',
        'disc unavailable, unreadable or unverified; inspect status before PLAY':
            'web.error.playback.disc_unavailable',
        'EJECT blocked: idle drive state unverified': 'web.error.playback.eject_unverified',
    }
    translation_key = known.get(value, 'web.error.playback.generic')
    english = catalog('en')
    return catalog(active_language(state_dir)).get(translation_key, english[translation_key])
