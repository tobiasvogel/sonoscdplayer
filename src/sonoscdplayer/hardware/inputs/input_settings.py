"""Bounded startup-only input tuning; pin and electrical configuration stay in TOML.

The web editor may later stage input-settings.json; reading it must never
silently turn a corrupt document into another input configuration.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from sonoscdplayer.system.state_files import default_state_dir

FILE_NAME = 'input-settings.json'
MAX_BYTES = 4096
# These are non-electrical, restart-only settings. Never accept pin/source,
# pull, active level or power-hold edits from the browser.
BOUNDS = {
    'gpio.poll_interval_ms': (1, 1000),
    'volume.repeat_delay_ms': (100, 5000),
    'volume.repeat_interval_ms': (50, 2000),
    'encoder_input.button_debounce_ms': (0, 250),
}
STEPS = 'encoder_input.steps_per_detent'
INVERT = 'encoder_input.invert_direction'
FIELDS = frozenset(BOUNDS) | {STEPS, INVERT}


def valid(setting_name, value):
    """True if ``value`` is allowed for this input setting."""
    if setting_name in BOUNDS:
        low, high = BOUNDS[setting_name]
        return type(value) is int and low <= value <= high
    if setting_name == STEPS:
        return type(value) is int and value in (1, 2, 4)
    return setting_name == INVERT and type(value) is bool


def read_settings(directory=None):
    """Return (validated changes, revision); refuse malformed saved state."""
    root = Path(directory) if directory is not None else default_state_dir()
    path = root / FILE_NAME
    try:
        file_descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except FileNotFoundError:
        return {}, 'none'
    except OSError as exc:
        raise ValueError('input settings unreadable') from exc
    try:
        file_status = os.fstat(file_descriptor)
        if not stat.S_ISREG(file_status.st_mode) or not 0 < file_status.st_size <= MAX_BYTES:
            raise ValueError('input settings file invalid')
        with os.fdopen(file_descriptor, 'rb') as stream:
            file_descriptor = -1
            file_bytes = stream.read(MAX_BYTES + 1)
    finally:
        if file_descriptor >= 0:
            os.close(file_descriptor)
    if len(file_bytes) > MAX_BYTES:
        raise ValueError('input settings too large')
    try:
        stored_settings = json.loads(file_bytes.decode('utf-8'))
    except (ValueError, UnicodeError) as exc:
        raise ValueError('input settings invalid JSON') from exc
    if (type(stored_settings) is not dict or set(stored_settings) != {'version', 'values'} or
            type(stored_settings['version']) is not int or stored_settings['version'] != 1 or
            type(stored_settings['values']) is not dict or
            any(setting_name not in FIELDS or not valid(setting_name, value)
                for setting_name, value in stored_settings['values'].items())):
        raise ValueError('input settings invalid values')
    return dict(stored_settings['values']), sha256(file_bytes).hexdigest()


def apply_settings(config, changes):
    """Apply only validated timing/direction settings to the parsed Config."""
    if type(changes) is not dict or any(not valid(setting_name, setting_value)
                                        for setting_name, setting_value in changes.items()):
        raise ValueError('invalid input settings overlay')
    updated_config = config
    if 'gpio.poll_interval_ms' in changes:
        updated_config = replace(updated_config, poll_interval_ms=changes['gpio.poll_interval_ms'])
    if 'volume.repeat_delay_ms' in changes:
        updated_config = replace(updated_config,
                                 volume_repeat_delay_ms=changes['volume.repeat_delay_ms'])
    if 'volume.repeat_interval_ms' in changes:
        updated_config = replace(updated_config,
                                 volume_repeat_interval_ms=changes['volume.repeat_interval_ms'])
    encoder = updated_config.encoder
    if 'encoder_input.button_debounce_ms' in changes:
        encoder = replace(encoder, switch=replace(
            encoder.switch, debounce_ms=changes['encoder_input.button_debounce_ms']))
    if STEPS in changes:
        encoder = replace(encoder, steps_per_detent=changes[STEPS])
    if INVERT in changes:
        encoder = replace(encoder, invert_direction=changes[INVERT])
    return replace(updated_config, encoder=encoder)


def merged_settings(config, directory=None):
    """The input configuration with the settings saved from the web client applied."""
    changes, _ = read_settings(directory)
    return apply_settings(config, changes)
