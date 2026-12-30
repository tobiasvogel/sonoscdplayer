#!/usr/bin/env python3
"""Interactive, conservative first-pass player.toml configuration wizard.

Preview never modifies files. Apply delegates backup, idle checks, atomic swap,
service restart and rollback to config_swap.py. Existing TOML comments and
unrelated values are preserved verbatim.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import string
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SWAP_PATH = ROOT / 'tools' / 'config_swap.py'
LIMITS = (16, 512)
# Align these ranges and constraints with player.service and drive.power.
FIELD_RANGES = {
    ('streaming', 'max_buffer_mib'): LIMITS,
    ('audio_startup', 'pcm_timeout_seconds'): (5, 120),
    ('audio_startup', 'start_buffer_seconds'): (5, 3600),
    ('sonos', 'request_timeout_seconds'): (1, 30),
    ('sonos', 'timing_threshold_seconds'): (0, 60),
    ('drive_power', 'keepalive_interval_seconds'): (3, 3600),
    ('drive_power', 'idle_spin_down_seconds'): (30, 86400),
    ('metadata.musicbrainz', 'timeout_seconds'): (1, 30),
    ('metadata.gnudb', 'timeout_seconds'): (1, 30),
    ('metadata.matching', 'confidence_threshold'): (0, 100),
    ('metadata.matching', 'minimum_margin'): (0, 100),
    ('metadata.matching', 'minimum_track_titles'): (1, 99),
    ('ui.cover', 'max_dimension_px'): (64, 2048),
    ('ui.cover', 'jpeg_quality'): (40, 95),
    ('ui.cover', 'budget_mb'): (1, 10000),
    ('led_outputs', 'pwm_hz'): (50, 1000),
    ('led_outputs', 'tick_ms'): (10, 250),
    ('led_outputs', 'error_hold_ms'): (0, 60000),
    ('standby', 'idle_minutes'): (1, 240),
    ('led_outputs.ambient', 'timeout_ms'): (10, 1000),
    ('led_outputs.ambient', 'poll_ms'): (100, 60000),
    ('led_outputs.ambient', 'stale_ms'): (100, 120000),
    ('led_outputs.ambient', 'smoothing_ms'): (0, 60000),
}
DRIVE_STRATEGIES = ('off', 'start', 'keepalive', 'power_condition', 'auto')
# Optional values are taken from the shipped reference configuration.
REFERENCE = ROOT / "config" / "player.example.toml"
UI_REFERENCE = ROOT / 'config' / 'ui.example.toml'
UI_SERVICES = ('sonoscdplayer-player.service', 'sonoscdplayer-oled.service')
UI_FIELDS = (
    ('ui', 'language', 'Interface language (de/en)', 'language'),
    ('ui', 'use_antialiasing', 'Smooth display text edges', 'bool'),
    ('ui', 'theme', 'Display theme (colors)', 'theme'),
    ('ui.text_input', 'extra_characters', 'Extra encoder text characters', 'extra_chars'),
    ('ui.cover', 'mode', 'Cover art mode (auto/on/off)', 'cover_mode'),
    ('ui.cover', 'max_dimension_px', 'Maximum cover dimension (pixels)', 'int'),
    ('ui.cover', 'jpeg_quality', 'JPEG quality', 'int'),
    ('ui.cover', 'budget_mb', 'Cover cache budget (MB)', 'int'),
)

FIELDS = (
    ('streaming', 'max_buffer_mib', 'PCM ring buffer (MiB)', 'int'),
    ('metadata', 'enabled', 'Enable CD metadata', 'bool'),
    ('metadata', 'read_cd_text', 'Read CD-TEXT from discs', 'bool'),
    ('metadata', 'online_lookup', 'Look up metadata online', 'bool'),
    ('metadata.musicbrainz', 'enabled', 'Enable MusicBrainz provider', 'bool'),
    ('metadata.musicbrainz', 'timeout_seconds', 'MusicBrainz request timeout (seconds)', 'int'),
    ('metadata.gnudb', 'enabled', 'Use GnuDB if MusicBrainz is unavailable/not found', 'bool'),
    ('metadata.gnudb', 'timeout_seconds', 'GnuDB request timeout (seconds)', 'int'),
    ('metadata.gnudb', 'endpoint', 'GnuDB HTTPS CGI endpoint', 'https_url'),
    ('metadata.gnudb', 'contact_email', 'GnuDB contact email (sent to server)', 'contact_email'),
    ('metadata', 'auto_match', 'Automatically select matched releases', 'bool'),
    ('metadata.matching', 'confidence_threshold', 'Matching confidence threshold (0..100)', 'int'),
    ('metadata.matching', 'minimum_margin', 'Minimum score margin (0..100)', 'int'),
    ('metadata.matching', 'minimum_track_titles', 'Minimum comparable titles (1..99)', 'int'),
    ('metadata.matching', 'rule_languages', 'Metadata language packs (JSON list)', 'string_list'),
    ('metadata.matching', 'soft_suffixes', 'Soft edition suffixes (JSON list)', 'string_list'),
    ('metadata.matching', 'protected_suffixes', 'Protected edition suffixes (JSON list)', 'string_list'),
    ('sonos', 'use_queue', 'Use the Sonos queue', 'bool'),
    ('sonos', 'request_timeout_seconds', 'Sonos SOAP request timeout (seconds)', 'float_range'),
    ('sonos', 'timing_diagnostics', 'Enable Sonos timing diagnostics', 'bool'),
    ('sonos', 'timing_threshold_seconds', 'Sonos timing log threshold (seconds)', 'float_range'),
    ('playback', 'continue', 'Continue to the next track', 'bool'),
    ('audio_startup', 'prebuffer_before_sonos', 'Prebuffer audio before Sonos starts', 'bool'),
    ('audio_startup', 'pcm_timeout_seconds', 'PCM startup timeout (seconds)', 'int'),
    ('audio_startup', 'start_buffer', 'Start buffer: read the track start in advance (recommended)', 'bool'),
    ('audio_startup', 'start_buffer_seconds', 'Start buffer length (seconds)', 'int'),
    ('drive_power', 'enabled', 'Enable CD drive power management', 'bool'),
    ('drive_power', 'strategy', 'CD drive power strategy', 'strategy'),
    ('drive_power', 'keepalive_interval_seconds', 'Drive keepalive interval (seconds)', 'int'),
    ('drive_power', 'idle_spin_down_seconds', 'Idle spin-down after (seconds; off disables)', 'optional_int'),
    ('sonos', 'album_prefix', 'Album prefix shown in Sonos', 'album_prefix'),
    ('service', 'shutdown_policy', 'Playback behavior on shutdown', 'shutdown_policy'),
    ('standby', 'enabled', 'Enable standby (display off when idle)', 'bool'),
    ('standby', 'idle_minutes', 'Standby after idle minutes', 'int'),
    ('led_outputs', 'pwm_hz', 'LED PWM frequency (Hz)', 'int'),
    ('led_outputs', 'tick_ms', 'LED animation tick (ms)', 'int'),
    ('led_outputs', 'brightness', 'LED base brightness (0.0..1.0)', 'float01'),
    ('led_outputs', 'active_high', 'LED outputs active-high', 'bool'),
    ('led_outputs', 'error_hold_ms', 'LED error hold (ms)', 'int'),
    ('led_outputs', 'standby_brightness', 'Power LED brightness in standby (0.0..1.0)', 'float01'),
    ('led_outputs.ambient', 'enabled', 'Enable ambient LED brightness', 'bool'),
    ('led_outputs.ambient', 'timeout_ms', 'Ambient sensor timeout (ms)', 'int'),
    ('led_outputs.ambient', 'poll_ms', 'Ambient sensor poll interval (ms)', 'int'),
    ('led_outputs.ambient', 'stale_ms', 'Ambient sensor stale threshold (ms)', 'int'),
    ('led_outputs.ambient', 'smoothing_ms', 'Ambient brightness smoothing (ms)', 'int'),
    ('led_outputs.ambient', 'min_brightness', 'Minimum ambient brightness (0..1)', 'float01'),
    ('led_outputs.ambient', 'max_brightness', 'Maximum ambient brightness (0..1)', 'float01'),
    ('led_outputs.ambient', 'fallback_brightness', 'Fallback ambient brightness (0..1)', 'float01'),
    ('led_outputs.ambient', 'lux_dark', 'Dark calibration (lux)', 'float_lux'),
    ('led_outputs.ambient', 'lux_bright', 'Bright calibration (lux)', 'float_lux'),
)
SECTION = re.compile(r'^\s*\[([^\]]+)\]\s*(?:#.*)?$')
ASSIGN = re.compile(r"^(\s*)([A-Za-z0-9_-]+)(\s*=\s*)(\"(?:\\.|[^\"\\])*\"|'[^']*'|[^#\r\n]*?)(\s*(?:#.*)?)$")


def total_ram_mib(meminfo: Path = Path('/proc/meminfo')) -> int:
    """Report physical RAM (MemTotal), never fluctuating MemAvailable."""
    for line in meminfo.read_text(encoding='ascii').splitlines():
        match = re.fullmatch(r'MemTotal:\s*(\d+)\s+kB\s*', line)
        if match:
            return int(match.group(1)) // 1024
    raise ValueError('MemTotal not found in /proc/meminfo')


def suggested_buffer(total_mib: int) -> int:
    """10% of total RAM, nearest MiB, clamped to the configured supported range."""
    if not isinstance(total_mib, int) or total_mib <= 0:
        raise ValueError('invalid total RAM')
    return max(LIMITS[0], min(LIMITS[1], (total_mib + 5) // 10))


def existing_values(parsed: dict, reference: dict) -> dict[tuple[str, str], object]:
    """Use shipped defaults for absent optional keys; do not invent required ones."""
    current = {}
    for section, key, _, kind in FIELDS:
        group = parsed
        default_group = reference
        for component in section.split('.'):
            group = group.get(component, {}) if isinstance(group, dict) else None
            default_group = (default_group.get(component, {})
                             if isinstance(default_group, dict) else None)
        if not isinstance(group, dict):
            raise ValueError(f'invalid [{section}] section')
        if key in group:
            value = group[key]
        elif (section, key) == ('drive_power', 'idle_spin_down_seconds'):
            # Unlike the example, the runtime default for an omitted value is off.
            value = None
        elif (section, key) == ('streaming', 'max_buffer_mib'):
            raise ValueError('missing required [streaming].max_buffer_mib')
        else:
            value = default_group.get(key) if isinstance(default_group, dict) else None
            if value is None:
                raise ValueError(f'no reference default for {section}.{key}')
        field = (section, key)
        bounds = FIELD_RANGES.get(field)
        if ((kind == 'int' and (type(value) is not int or not bounds[0] <= value <= bounds[1]))
                or (kind == 'optional_int' and value is not None
                    and (type(value) is not int or not bounds[0] <= value <= bounds[1]))
                or (kind == 'strategy' and (type(value) is not str or value not in DRIVE_STRATEGIES))
                or (kind == 'shutdown_policy' and (type(value) is not str or value not in
                                                   ('stop_owned', 'leave_playing')))
                or (kind == 'album_prefix' and not valid_album_prefix(value))
                or (kind == 'https_url' and not valid_gnudb_endpoint(value))
                or (kind == 'contact_email' and not valid_gnudb_contact(value))
                or (kind == 'float_range' and (type(value) not in (int, float)
                    or not bounds[0] <= value <= bounds[1]))
                or (kind == 'float01' and (type(value) not in (int, float) or
                    not math.isfinite(value) or not 0 <= value <= 1))
                or (kind == 'float_lux' and (type(value) not in (int, float) or
                    not math.isfinite(value) or value < 0))
                or (kind == 'string_list' and (type(value) is not list or
                    len(value) > 100 or any(type(list_item) is not str for list_item in value)))
                or (kind == 'bool' and type(value) is not bool)):
            raise ValueError(f'invalid {section}.{key}')
        current[(section, key)] = value
    return current


def valid_gnudb_endpoint(value):
    """Permit HTTPS CGI endpoints only; no credentials or query parameters."""
    from urllib.parse import urlsplit
    if type(value) is not str or not 1 <= len(value) <= 2048 or any(
            not character.isprintable() or character.isspace() for character in value):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == 'https' and bool(parsed.hostname) and
                parsed.username is None and parsed.password is None and
                parsed.port in (None, 443) and parsed.hostname not in ('localhost',) and bool(parsed.path) and
                not parsed.query and not parsed.fragment)
    except ValueError:
        return False


def valid_album_prefix(value):
    """Validate only printable, single-line Sonos album prefixes (max 64 chars)."""
    return (type(value) is str and len(value) <= 64 and
            all(character.isprintable() for character in value))


def valid_extra_characters(value):
    """Match the encoder's extra character rules; reject lossy input."""
    if type(value) is not str or len(value) > 64:
        return False
    ascii_chars = string.ascii_letters + string.digits + string.punctuation
    return (len(set(value)) == len(value) and all(
        character.isprintable() and not character.isspace() and character not in ascii_chars
        for character in value))


def valid_gnudb_contact(value):
    """Match the runtime's restricted CDDB hello contact syntax."""
    sys.path.insert(0, str(ROOT / 'src'))
    from sonoscdplayer.metadata.gnudb import valid_contact_email
    return valid_contact_email(value)


def theme_names() -> tuple[str, ...]:
    """Names of the built-in themes and of those in <config dir>/themes."""
    sys.path.insert(0, str(ROOT / 'src'))
    from sonoscdplayer.ui.renderers.theme import available_themes
    return tuple(sorted(available_themes()))


def valid_theme_name(value) -> bool:
    sys.path.insert(0, str(ROOT / 'src'))
    from sonoscdplayer.ui.renderers.theme import valid_name
    return valid_name(value)


def existing_ui_values(parsed: dict, reference: dict) -> dict[tuple[str, str], object]:
    """Read optional ui.toml values without altering unrelated UI preferences."""
    current = {}
    for section, key, _, kind in UI_FIELDS:
        group, defaults = parsed, reference
        for part in section.split('.'):
            group = group.get(part, {}) if isinstance(group, dict) else None
            defaults = defaults.get(part, {}) if isinstance(defaults, dict) else None
        if not isinstance(group, dict) or not isinstance(defaults, dict):
            raise ValueError(f'invalid [{section}] section')
        value = group.get(key, defaults.get(key))
        bounds = FIELD_RANGES.get((section, key))
        if ((kind == 'int' and (type(value) is not int or not bounds[0] <= value <= bounds[1]))
                or (kind == 'bool' and type(value) is not bool)
                or (kind == 'language' and (type(value) is not str or value not in ('de', 'en')))
                or (kind == 'extra_chars' and not valid_extra_characters(value))
                or (kind == 'theme' and not valid_theme_name(value))
                or (kind == 'cover_mode' and (type(value) is not str
                                              or value not in ('auto', 'on', 'off')))):
            raise ValueError(f'invalid {section}.{key}')
        current[(section, key)] = value
    return current


def render_value(value: object) -> str:
    if value is None:
        return 'off'  # Only used for a removed optional idle spin-down setting.
    if type(value) is bool:
        return 'true' if value else 'false'
    if type(value) is str:
        return json.dumps(value, ensure_ascii=False)
    if type(value) is list:
        if any(type(list_item) is not str for list_item in value):
            raise ValueError('only string lists can be edited')
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def replace_values(toml_text: str, changes: dict[tuple[str, str], object]) -> str:
    """Change selected values, inserting only changed optional missing keys."""
    lines = toml_text.splitlines(keepends=True)
    section = None
    found = set()
    section_positions = {}
    for index, line in enumerate(lines):
        bare = line.rstrip('\r\n')
        section_match = SECTION.fullmatch(bare)
        if section_match:
            section = section_match.group(1)
            section_positions.setdefault(section, []).append(index)
        assignment = ASSIGN.fullmatch(bare)
        if assignment and (section, assignment.group(2)) in changes:
            key = (section, assignment.group(2))
            if key in found:
                raise ValueError(f'duplicate configuration key {section}.{key[1]}')
            found.add(key)
            eol = line[len(bare):]
            if changes[key] is None:
                # TOML has no null. Missing idle_spin_down_seconds means disabled.
                lines[index] = ''
            else:
                lines[index] = (assignment.group(1) + assignment.group(2) + assignment.group(3)
                                + render_value(changes[key]) + assignment.group(5) + eol)
    missing = {key for key in changes.keys() - found if changes[key] is not None}
    if any(section == 'streaming' for section, _ in missing):
        raise ValueError('missing required [streaming].max_buffer_mib')
    # Insert a missing key at the end of its existing top-level table, before
    # the next table header (possibly a nested subsection). Missing tables are
    # inserted at the beginning, avoiding TOML parent-after-child conflicts.
    inserts = []
    grouped = {}
    for section, key in sorted(missing):
        grouped.setdefault(section, []).append(f'{key} = {render_value(changes[(section, key)])}\n')
    for section, additions in grouped.items():
        if section in section_positions:
            start = section_positions[section][0] + 1
            stop = next((i for i in range(start, len(lines))
                         if SECTION.fullmatch(lines[i].rstrip('\r\n'))), len(lines))
            if stop and lines[stop - 1] and not lines[stop - 1].endswith(('\n', '\r')):
                additions.insert(0, '\n')
            inserts.append((stop, additions))
        elif '.' in section:
            # Nested table after existing top-level tables is always legal TOML.
            # Inserting it at the beginning could create an implicit parent and
            # make the existing explicit parent declaration invalid.
            if lines and not lines[-1].endswith(('\n', '\r')):
                additions.insert(0, '\n')
            inserts.append((len(lines), [f'\n[{section}]\n', *additions]))
        else:
            inserts.append((0, [f'[{section}]\n', *additions, '\n']))
    for position, additions in sorted(inserts, key=lambda p: p[0], reverse=True):
        lines[position:position] = additions
    result = ''.join(lines)
    tomllib.loads(result)
    return result


FIELD_HELP = {
    ('ui', 'language'): ('Language in ui.toml. A language already selected on the '
                           'device is saved in ui.json and takes precedence.'),
    ('ui', 'use_antialiasing'): ('Smooth text edges on the display; false keeps crisp pixels.'),
    ('ui', 'theme'): ('Colors of the display: a built-in theme or your own file in '
                      '/etc/sonoscdplayer/themes (<name>.toml, see docs/THEMES.md). '
                      'Grayscale displays show only the brightness of the colors.'),
    ('ui.text_input', 'extra_characters'): ('Additional printable non-whitespace characters '
        'available for names entered with the encoder (not Wi-Fi passwords). '
        'Up to 64 characters; use - to clear the list.'),
    ('streaming', 'max_buffer_mib'): (
        'RAM used for PCM and the next track read-ahead. Valid range: 16..512 MiB. '
        'The recommendation is 10% of total physical RAM, capped at 512 MiB.'),
    ('metadata', 'enabled'): 'Enable CD metadata processing, including local titles and cover lookup.',
    ('metadata', 'read_cd_text'): 'Read titles directly from the inserted CD before online lookup.',
    ('metadata', 'online_lookup'): 'Allow online release identification when CD metadata is enabled.',
    ('metadata.musicbrainz', 'enabled'): 'Enable MusicBrainz as an online metadata provider.',
    ('metadata.musicbrainz', 'timeout_seconds'): 'One MusicBrainz request timeout: 1..30 seconds.',
    ('metadata', 'auto_match'): 'Select an unambiguous MusicBrainz release automatically.',
    ('metadata.matching', 'confidence_threshold'): 'Required matching score for ambiguous releases: 0..100.',
    ('metadata.matching', 'minimum_margin'): 'Minimum lead over competing release candidates: 0..100.',
    ('metadata.matching', 'minimum_track_titles'): 'Minimum CD-TEXT titles for ambiguous matches: 1..99.',
    ('ui.cover', 'mode'): ('auto downloads only when a display or Sonos uses covers; '
                           'on always enables cover downloads; off disables them.'),
    ('ui.cover', 'max_dimension_px'): 'Maximum cached image dimension: 64..2048 pixels.',
    ('ui.cover', 'jpeg_quality'): 'JPEG compression quality: 40..95.',
    ('ui.cover', 'budget_mb'): 'Maximum cover cache size: 1..10000 MB.',
    ('sonos', 'use_queue'): 'Add CD tracks to the Sonos queue so album and artist are visible.',
    ('sonos', 'request_timeout_seconds'): ('SOAP connect/read timeout: 1..30 seconds; '
                                          'not a total command deadline.'),
    ('sonos', 'timing_diagnostics'): 'Log passive Sonos operation timings without extra requests.',
    ('sonos', 'timing_threshold_seconds'): ('Log successful operations taking at least this '
                                            'many seconds (0..60); failures are always logged '
                                            'when timing diagnostics are enabled.'),
    ('playback', 'continue'): 'Automatically play the next CD track after one ends.',
    ('audio_startup', 'start_buffer'): (
        'Recommended. While idle the player reads the start of the selected track into RAM, '
        'so PLAY starts within about two seconds instead of ten or more. The drive reads '
        'briefly after a CD is read, after STOP and after a track change; playing always '
        'comes first.'),
    ('audio_startup', 'start_buffer_seconds'): (
        'Seconds of audio read in advance: 20 covers typical drives (see '
        'tools/measure_drive_start.py). About 0.17 MiB per second; at most what fits '
        '[streaming] max_buffer_mib.'),
    ('audio_startup', 'prebuffer_before_sonos'): (
        'Wait for initial CD audio before asking Sonos to start playback.'),
    ('audio_startup', 'pcm_timeout_seconds'): (
        'Time allowed for initial PCM audio from the CD reader: 5..120 seconds.'),
    ('drive_power', 'enabled'): 'Allow controlled power management of the CD drive.',
    ('drive_power', 'strategy'): (
        'off disables motor control; start issues a motor start; keepalive keeps the '
        'drive awake; power_condition uses supported drive firmware; auto probes '
        'capabilities and falls back to keepalive.'),
    ('drive_power', 'keepalive_interval_seconds'): (
        'Interval between keepalive checks when active: 3..3600 seconds.'),
    ('drive_power', 'idle_spin_down_seconds'): (
        'After this much safe inactivity the drive may spin down: 30..86400 seconds. '
        'Type off to disable. Requires enabled drive management with auto or '
        'keepalive strategy; cannot combine with mode-page overrides.'),
    ('sonos', 'album_prefix'): ('Text prefixed to CD albums in Sonos. Up to 64 printable '
                               'characters; trailing spaces are preserved. Type - to clear.'),
    ('service', 'shutdown_policy'): ('stop_owned stops playback started by this player on '
                                    'shutdown; leave_playing leaves it playing.'),
    ('led_outputs', 'pwm_hz'): 'Software PWM frequency, 50..1000 Hz.',
    ('led_outputs', 'tick_ms'): 'LED animation update interval, 10..250 ms.',
    ('led_outputs', 'brightness'): 'Base LED brightness, decimal 0.0..1.0.',
    ('led_outputs', 'active_high'): 'Only change if the installed LED circuit requires it.',
    ('led_outputs', 'error_hold_ms'): 'Keep LED fault indication for 0..60000 ms.',
    ('led_outputs', 'standby_brightness'): ('Power LED in standby, decimal 0.0..1.0 '
                                            '(as low as still visible); the network LED is off.'),
    ('standby', 'enabled'): ('Switch the display off and dim the LEDs when nothing plays '
                             'and no key was pressed for a while. Any key wakes it.'),
    ('standby', 'idle_minutes'): 'Minutes without a key press and without playback: 1..240.',
    ('led_outputs.ambient', 'enabled'): 'Use the configured ambient sensor daemon when available.',
    ('led_outputs.ambient', 'timeout_ms'): 'Sensor response timeout: 10..1000 ms.',
    ('led_outputs.ambient', 'poll_ms'): 'Sensor polling interval: 100..60000 ms.',
    ('led_outputs.ambient', 'stale_ms'): 'Maximum sensor age: 100..120000 ms; cannot be below poll_ms.',
    ('led_outputs.ambient', 'smoothing_ms'): 'Brightness transition smoothing: 0..60000 ms.',
    ('led_outputs.ambient', 'min_brightness'): 'Minimum LED brightness: 0..1; cannot exceed maximum.',
    ('led_outputs.ambient', 'max_brightness'): 'Maximum LED brightness: 0..1; cannot be below minimum.',
    ('led_outputs.ambient', 'fallback_brightness'): 'Brightness if the sensor is unavailable: 0..1.',
    ('led_outputs.ambient', 'lux_dark'): 'Illuminance at the dark end: nonnegative finite lux.',
    ('led_outputs.ambient', 'lux_bright'): 'Illuminance at the bright end: greater than lux_dark.',
    ('metadata.gnudb', 'enabled'): 'Use GnuDB only if MusicBrainz fails or has no release.',
    ('metadata.gnudb', 'timeout_seconds'): 'Each GnuDB HTTP request: 1..30 seconds.',
    ('metadata.gnudb', 'endpoint'): 'HTTPS-only CDDB CGI URL; no credentials, query or fragment.',
    ('metadata.gnudb', 'contact_email'): ('Optional email sent to the configured GnuDB server with every lookup. '
                                          'Never included in journal diagnostics. Type - to clear.'),
    ('metadata.matching', 'rule_languages'): 'JSON list of installed pack codes, e.g. ["de", "fr"].',
    ('metadata.matching', 'soft_suffixes'): 'JSON list of qualifiers that may differ.',
    ('metadata.matching', 'protected_suffixes'): 'JSON list of qualifiers that block wrong editions.',
}
MENU_GROUPS = (
    ('Streaming and playback', (('streaming', 'max_buffer_mib'), ('playback', 'continue'))),
    ('CD metadata', (
        ('metadata', 'enabled'), ('metadata', 'read_cd_text'),
        ('metadata', 'online_lookup'), ('metadata.musicbrainz', 'enabled'),
        ('metadata.musicbrainz', 'timeout_seconds'), ('metadata', 'auto_match'))),
    ('Sonos', (('sonos', 'use_queue'), ('sonos', 'request_timeout_seconds'),
               ('sonos', 'timing_diagnostics'), ('sonos', 'timing_threshold_seconds'))),
    ('CD drive and power management', (
        ('drive_power', 'enabled'), ('drive_power', 'strategy'),
        ('drive_power', 'keepalive_interval_seconds'), ('drive_power', 'idle_spin_down_seconds'))),
    ('Audio startup', (
        ('audio_startup', 'prebuffer_before_sonos'), ('audio_startup', 'pcm_timeout_seconds'),
        ('audio_startup', 'start_buffer'), ('audio_startup', 'start_buffer_seconds'))),
    ('Release matching (advanced)', (
        ('metadata.matching', 'confidence_threshold'),
        ('metadata.matching', 'minimum_margin'),
        ('metadata.matching', 'minimum_track_titles'))),
)


UI_MENU_GROUP = ('Cover art and cache (ui.toml)', tuple((section, key) for section, key, _, _ in UI_FIELDS if section == 'ui.cover'))
UI_LANGUAGE_GROUP = ('Interface language, display theme and text input (ui.toml)',
                     tuple((section, key) for section, key, _, _ in UI_FIELDS
                           if section != 'ui.cover'))
LED_MENU_GROUP = ('LED outputs and ambient brightness (player.toml)',
                  tuple((section, key) for section, key, _, _ in FIELDS
                        if section.startswith('led_outputs')))
MATCHING_MENU_GROUP = ('Matching language packs and edition descriptors (player.toml)',
                       tuple((section, key) for section, key, _, kind in FIELDS
                             if section == 'metadata.matching' and kind == 'string_list'))
def gnudb_queries_allowed() -> bool:
    """GnuDB stays locked until GnuDB confirms the registration (metadata/gnudb.py)."""
    sys.path.insert(0, str(ROOT / 'src'))
    from sonoscdplayer.metadata.gnudb import GNUDB_QUERIES_ALLOWED
    return GNUDB_QUERIES_ALLOWED


# While GnuDB is locked, its switch is not offered (it would have no effect).
PROVIDER_MENU_GROUP = ('CD metadata provider fallback (player.toml)',
                       tuple((section, key) for section, key, _, _ in FIELDS
                             if section == 'metadata.gnudb'
                             and (key != 'enabled' or gnudb_queries_allowed())))
def configuration_sections(include_ui: bool):
    """Return the numbered menu and its editable subgroups; empty groups are actions."""
    sections = {
        '1': ('Optical drive', (MENU_GROUPS[3],)),
        '2': ('Audio and buffering', (MENU_GROUPS[0], MENU_GROUPS[4])),
        '3': ('Sonos', (MENU_GROUPS[2], ('Album prefix', (('sonos', 'album_prefix'),)))),
        '4': ('Display (change with --apply --display-switch)', ()),
        '5': ('Buttons and rotary encoder (preview)', ()),
        '6': ('LEDs and ambient light', (LED_MENU_GROUP,)),
        '7': ('CD metadata and cover art', (MENU_GROUPS[1], PROVIDER_MENU_GROUP,
                                            MENU_GROUPS[5], MATCHING_MENU_GROUP)),
        '9': ('System and services', (('Shutdown behavior', (('service', 'shutdown_policy'),)),
                                      ('Standby (display off when idle)',
                                       (('standby', 'enabled'), ('standby', 'idle_minutes'))))),
    }
    if include_ui:
        heading, groups = sections['7']
        sections['7'] = heading, (*groups, UI_MENU_GROUP)
        sections['8'] = ('User interface', (UI_LANGUAGE_GROUP,))
    return dict(sorted(sections.items(), key=lambda item: int(item[0])))


def ask(label: str, current: object, suggestion: object, kind: str,
        *, help_text: str = '', bounds=None, choices=(), read=input, out=print) -> object:
    """Enter explicitly accepts the suggestion; k leaves current untouched."""
    while True:
        answer = read(f'{label} (current: {render_value(current)}; '
                      f'recommended: {render_value(suggestion)}) '
                      f'[{render_value(suggestion)}] (k=keep, ?=help): ')
        value = answer.strip()
        if value == '?':
            out(help_text or 'Enter a value or k to keep the existing setting.')
            continue
        if not value:
            return suggestion
        if value.lower() == 'k':
            return current
        if kind in ('int', 'optional_int'):
            if kind == 'optional_int' and value.lower() == 'off':
                return None
            low, high = bounds or LIMITS
            # Whole numbers, or hexadecimal like 0x27 (I2C addresses).
            if re.fullmatch(r'\d+', value) and low <= int(value) <= high:
                return int(value)
            if re.fullmatch(r'0[xX][0-9a-fA-F]+', value) and low <= int(value, 16) <= high:
                return int(value, 16)
            out(f'Enter a whole number from {low} to {high}'
                + (' or off.' if kind == 'optional_int' else '.'))
        elif kind == 'language':
            if value.lower() in ('de', 'en'):
                return value.lower()
            out('Choose de or en.')
        elif kind == 'extra_chars':
            if value == '-':
                return ''
            if valid_extra_characters(value):
                return value
            out('Enter up to 64 printable non-whitespace characters, or - to clear.')
        elif kind == 'theme':
            if value in choices:
                return value
            out('Choose one of: ' + ', '.join(choices))
        elif kind == 'cover_mode':
            if value.lower() in ('auto', 'on', 'off'):
                return value.lower()
            out('Choose auto, on or off.')
        elif kind == 'strategy':
            if value.lower() in choices:
                return value.lower()
            out('Choose one of: ' + ', '.join(choices))
        elif kind == 'float_range':
            low, high = bounds
            try:
                number = float(value)
            except ValueError:
                number = float('nan')
            if low <= number <= high:
                return number
            out(f'Enter a finite number from {low} to {high}.')
        elif kind == 'float01':
            if re.fullmatch(r'(?:0(?:\.\d+)?|1(?:\.0+)?)', value):
                return float(value)
            out('Enter a finite decimal brightness between 0 and 1.')
        elif kind == 'float_lux':
            if re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', value):
                number = float(value)
                if math.isfinite(number):
                    return number
            out('Enter a nonnegative finite decimal lux value.')
        elif kind == 'https_url':
            if valid_gnudb_endpoint(value):
                return value
            out('Enter a valid HTTPS CGI URL without credentials, query or fragment.')
        elif kind == 'contact_email':
            if value == '-':
                return ''
            if valid_gnudb_contact(value) and value:
                return value
            out('Enter a valid contact email, or - to clear it (sent to GnuDB).')
        elif kind == 'string_list':
            try:
                values = json.loads(value)
                if type(values) is list and len(values) <= 100 and all(
                        type(list_item) is str for list_item in values):
                    return values
            except (ValueError, TypeError):
                pass
            out('Enter a JSON list of strings, e.g. ["de", "fr"] or [].')
        elif kind == 'shutdown_policy':
            if value in ('stop_owned', 'leave_playing'):
                return value
            out('Choose stop_owned or leave_playing.')
        elif kind == 'album_prefix':
            if value == '-':
                return ''
            # Unlike other wizard inputs, a prefix may end in spaces.
            if valid_album_prefix(answer):
                return answer
            out('Enter up to 64 printable characters on one line, or - to clear.')
        elif value.lower() in ('y', 'yes', 'true', '1'):
            return True
        elif value.lower() in ('n', 'no', 'false', '0'):
            return False
        else:
            out('Enter yes or no.')


def validate_combination(staged, parsed=None):
    """Refuse power configurations rejected by drive.power at service startup."""
    enabled = staged[('drive_power', 'enabled')]
    strategy = staged[('drive_power', 'strategy')]
    idle = staged[('drive_power', 'idle_spin_down_seconds')]
    if idle is not None and (not enabled or strategy not in ('auto', 'keepalive')):
        raise ValueError('idle spin-down requires enabled drive power with auto or keepalive strategy')
    overrides = (parsed or {}).get('drive_power', {}).get('mode_page_overrides', {})
    if idle is not None and overrides:
        raise ValueError('idle spin-down cannot be combined with drive power mode-page overrides')


def pending_changes(current, staged):
    """Only differences from the installed config, including reverted choices."""
    return {field: value for field, value in staged.items() if value != current[field]}


def review(current, staged, *, out=print):
    changes = pending_changes(current, staged)
    out('\nPending changes:')
    if not changes:
        out('  None (the installed configuration will remain unchanged).')
    for section, key in changes:
        field = section, key
        out(f'  {section}.{key}: {render_value(current[field])} '
            f'-> {render_value(changes[field])}')
    return changes


DISPLAY_GROUPS = (
    ('Display controller', ('controller',)),
    ('GPIO wiring (BCM)', ('dc_pin', 'rst_pin', 'backlight_pin', 'backlight_control')),
    ('Rotation and color order', ('rotation', 'color_order')),
    ('SPI clock speed', ('spi_hz',)),
    ('Brightness and ambient light', ('contrast', 'ambient_auto')),
    ('Startup and shutdown behavior', ('adopt_boot_splash', 'preserve_on_exit')),
    ('Display error recovery', ('recover_on_error',)),
    ('I2C address (character LCDs)', ('i2c_bus', 'i2c_address')),
)
DISPLAY_RANGES = {'dc_pin': (0, 27), 'rst_pin': (0, 27), 'backlight_pin': (-1, 27),
                  'i2c_bus': (0, 9), 'i2c_address': (0x03, 0x77),
                  'spi_hz': (100000, 8000000), 'contrast': (0, 255)}
DISPLAY_LABELS = {'controller': 'Controller', 'dc_pin': 'DC pin (BCM)',
                  'rst_pin': 'RESET pin (BCM)',
                  'backlight_pin': 'Backlight pin (BCM; -1 = none, ST7735S/GC9A01: usually 9)',
                  'backlight_control': 'Backlight control (auto, switch, software_pwm, hardware_pwm)',
                  'i2c_bus': 'I2C bus (usually 1)',
                  'i2c_address': 'I2C address (e.g. 0x27 or 0x3F; i2cdetect -y 1 shows it)',
                  'rotation': 'Rotation (degrees)',
                  'color_order': 'Color order', 'spi_hz': 'SPI clock (Hz)',
                  'contrast': 'Contrast', 'ambient_auto': 'Automatic ambient brightness',
                  'adopt_boot_splash': 'Adopt matching boot splash',
                  'preserve_on_exit': 'Preserve frame on exit',
                  'recover_on_error': 'Recover after SPI error'}


def display_values(parsed):
    """Use runtime defaults, not example wiring; validate the complete table."""
    sys.path.insert(0, str(ROOT / 'src'))
    from sonoscdplayer.hardware.displays.pins import DisplayPins
    values = parsed.get('display', {})
    if not isinstance(values, dict) or set(values) - set(DisplayPins.__dataclass_fields__):
        raise ValueError('invalid [display] table')
    config = DisplayPins(**values)
    return {key: getattr(config, key) for key in DisplayPins.__dataclass_fields__}


def controller_defaults(controller, staged):
    """Values a controller needs that ``staged`` lacks: rotation, colors, backlight.

    Rotation and color order the controller cannot use, and a backlight pin
    it does not have (or needs), are replaced; anything usable is kept.
    """
    sys.path.insert(0, str(ROOT / 'src'))
    from sonoscdplayer.hardware.displays.runtime import backend_for
    backend = backend_for(controller)
    changes = {}
    if 'interface' in staged and staged['interface'] != backend.interface:
        changes['interface'] = backend.interface
    if staged['rotation'] not in backend.allowed_rotations:
        changes['rotation'] = backend.allowed_rotations[-1]
    if not backend.color and staged['color_order'] != 'rgb':
        changes['color_order'] = 'rgb'
    if backend.needs_backlight_pin and staged['backlight_pin'] == -1:
        changes['backlight_pin'] = 9
    if not backend.needs_backlight_pin and staged['backlight_pin'] != -1:
        changes['backlight_pin'] = -1
    return changes


def display_choice(label, original, staged, choices, *, read, out):
    while True:
        value = read(f'{label} ({"/".join(map(str, choices))}) [{staged}] (k=keep): ').strip().lower()
        if not value:
            return staged
        if value == 'k':
            return original
        for choice in choices:
            if value == str(choice):
                return choice
        out('Choose one of the displayed values.')


def display_preview(parsed, initial, *, interface_path=None, read=input, out=print):
    """Edit an in-memory candidate only. No hardware or configuration writes."""
    original = display_values(parsed)
    staged = dict(initial)
    out('Display changes are applied with --apply --display-switch (pins are checked first).')
    out('SPI0/CE0 is fixed. Verify wiring with power disconnected.')
    while True:
        out('\nDisplay')
        for number, (heading, _) in enumerate(DISPLAY_GROUPS, 1):
            out(f'  {number}. {heading}')
        out('  0. Back to main menu')
        selection = read('Select a subsection [0]: ').strip() or '0'
        if selection == '0':
            return staged
        if selection not in tuple(str(number) for number in range(1, len(DISPLAY_GROUPS) + 1)):
            out('Select one of the displayed submenu numbers.')
            continue
        _, keys = DISPLAY_GROUPS[int(selection) - 1]
        candidate = dict(staged)
        for key in keys:
            label = DISPLAY_LABELS[key]
            from sonoscdplayer.hardware.displays.runtime import BACKENDS
            backend = BACKENDS[candidate['controller']]
            from sonoscdplayer.hardware.displays.backlight import BACKLIGHT_CONTROLS
            choices = {'controller': tuple(BACKENDS),
                       'backlight_control': BACKLIGHT_CONTROLS,
                       'rotation': backend.allowed_rotations,
                       'color_order': ('rgb', 'bgr') if backend.color else ('rgb',)}.get(key)
            if choices is not None:
                candidate[key] = display_choice(label, original[key], candidate[key], choices,
                                                read=read, out=out)
            else:
                candidate[key] = ask(label, original[key], candidate[key],
                                     'int' if key in DISPLAY_RANGES else 'bool',
                                     bounds=DISPLAY_RANGES.get(key), read=read, out=out)
        if selection == '1':
            needed = controller_defaults(candidate['controller'], candidate)
            if needed:
                out(f"{candidate['controller'].upper()} also needs: " + ', '.join(
                    f'{DISPLAY_LABELS[key]} = {value}' for key, value in needed.items()))
                if read('Accept these additional changes? [y/N]: ').strip().lower() not in ('y', 'yes'):
                    continue
                candidate.update(needed)
        try:
            staged = display_values({'display': candidate})
        except ValueError as exc:
            out(f'Display configuration conflict: {exc}; previous selections kept.')


def interactive_choices(current, recommendation, *, parsed=None, ui_current=None,
                        interface_path=None, read=input, out=print):
    """Stage independent sections; review is the only way to finish with changes.

    Returning None means the user exited without accepting the review.
    Nothing is written by this function.
    """
    current = {**current, **(ui_current or {})}
    staged = dict(current)
    fields = {(section, key): (label, kind) for section, key, label, kind in (*FIELDS, *UI_FIELDS)}
    sections = configuration_sections(ui_current is not None)
    finish = 11
    while True:
        out('\nSonosCDPlayer Configuration')
        for number, (heading, _) in sections.items():
            out(f'  {number}. {heading}')
        out('')
        out(f'  {finish}. Review pending changes and finish')
        out('  0. Exit without applying changes')
        choice = read(f'Select a section [{finish}]: ').strip() or str(finish)
        if choice == '4':
            try:
                original = display_values(parsed or {})
                for key, value in original.items():
                    current.setdefault(('display', key), value)
                    staged.setdefault(('display', key), value)
                initial = {key: staged[('display', key)] for key in original}
                candidate = display_preview(parsed or {}, initial, interface_path=interface_path,
                                            read=read, out=out)
                staged.update({('display', key): value for key, value in candidate.items()})
            except ValueError as exc:
                out(f'Display configuration conflict: {exc}')
            continue
        if choice == '0':
            return None
        if choice == str(finish):
            try:
                validate_combination(staged, parsed)
            except ValueError as exc:
                out(f'Configuration conflict: {exc}')
                continue
            changes = review(current, staged, out=out)
            if any(section == 'display' for section, _ in changes):
                proposed = {key: value for (section, key), value in staged.items()
                            if section == 'display'}
                show_display_preflight(parsed or {}, proposed['controller'],
                                       interface_path=interface_path,
                                       proposed_display=proposed, out=out)
                out('Display changes are applied only with --apply --display-switch.')
            if ui_current is not None and (any(key in ui_current for key in changes)
                                           and any(key not in ui_current for key in changes)):
                out('Changes affect both player.toml and ui.toml. Apply one file '
                    'per run; return to a section and revert the other file changes.')
                continue
            answer = read('Finish with these selections? [y/N]: ').strip().lower()
            if answer in ('y', 'yes'):
                return changes
            continue
        if choice == '5':
            if pending_changes(current, staged):
                out('Finish or revert staged player/ui changes before opening the input assistant.')
                continue
            spec = importlib.util.spec_from_file_location(
                'sonos_input_configuration', ROOT / 'tools' / 'configure_inputs.py')
            if spec is None or spec.loader is None:
                out('Input assistant unavailable; no changes made.')
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.interactive_preview(interface_path, read=read, out=out)
            continue
        if choice not in sections:
            out('Select one of the displayed menu numbers.')
            continue
        heading, subgroups = sections[choice]
        if len(subgroups) == 1:
            heading, group_fields = subgroups[0]
        else:
            out(f'\n{heading}')
            for number, (label, _) in enumerate(subgroups, 1):
                out(f'  {number}. {label}')
            out('  0. Back to main menu')
            subchoice = read('Select a subsection [0]: ').strip() or '0'
            if subchoice == '0':
                continue
            options = {str(number): group for number, group in enumerate(subgroups, 1)}
            if subchoice not in options:
                out('Select one of the displayed submenu numbers.')
                continue
            heading, group_fields = options[subchoice]
        out(f'\n{heading} (press k to keep the original value)')
        for field in group_fields:
            label, kind = fields[field]
            suggestion = (recommendation if field == ('streaming', 'max_buffer_mib')
                          else staged[field])
            staged[field] = ask(label, current[field], suggestion, kind,
                                help_text=FIELD_HELP[field],
                                bounds=FIELD_RANGES.get(field),
                                choices=(DRIVE_STRATEGIES if kind == 'strategy' else
                                         theme_names() if kind == 'theme' else ()),
                                read=read, out=out)



def plan_update(changes, current, ui_current, *, player_path, ui_path, player_toml_text,
                ui_toml_text):
    """Select exactly one file; never attempt a partial two-file transaction."""
    player_changes = {key: value for key, value in changes.items() if key in current}
    ui_changes = {key: value for key, value in changes.items() if key in ui_current}
    if len(player_changes) + len(ui_changes) != len(changes):
        raise ValueError('unknown configuration change')
    if player_changes and ui_changes:
        raise ValueError('changes span player.toml and ui.toml; apply one file per run '
                         '(rollback is per file). Finish one group, rerun for the other.')
    if ui_changes and ui_toml_text is None:
        raise ValueError(f'{ui_path} does not exist; install ui.toml with tools/install_config.py first')
    is_ui_change = bool(ui_changes)
    path, original = (ui_path, ui_toml_text) if is_ui_change else (player_path, player_toml_text)
    updated = replace_values(original, ui_changes if is_ui_change else player_changes)
    updated_values = tomllib.loads(updated)
    if not is_ui_change and any(section == 'display' for section, _ in player_changes):
        display_values(updated_values)
    if not is_ui_change and any(section.startswith('led_outputs') for section, _ in player_changes):
        # Validate the COMPLETE staged LED config, not just individual fields.
        # Hardware pins are deliberately NOT editable here (BCM12/13 fixed).
        sys.path.insert(0, str(ROOT / 'src'))
        from sonoscdplayer.hardware.leds.led_service import OutputConfig
        from sonoscdplayer.hardware.sensors.ambient_light import AmbientConfig
        led = updated_values.get('led_outputs', {})
        ambient = led.get('ambient', {})
        if not isinstance(led, dict) or not isinstance(ambient, dict):
            raise ValueError('invalid LED configuration table')
        OutputConfig(**{key: value for key, value in led.items() if key != 'ambient'},
                     ambient=AmbientConfig(**ambient))
    if not is_ui_change and any(section == 'metadata.matching' and key in
                                ('rule_languages', 'soft_suffixes', 'protected_suffixes')
                                for section, key in player_changes):
        sys.path.insert(0, str(ROOT / 'src'))
        from sonoscdplayer.metadata.worker import matching_policy_from_config
        matching_policy_from_config(updated_values.get('metadata', {}))
    if not is_ui_change and any(section == 'metadata.gnudb' for section, _ in player_changes):
        sys.path.insert(0, str(ROOT / 'src'))
        from sonoscdplayer.metadata.worker import gnudb_settings_from_config
        gnudb_settings_from_config(updated_values.get('metadata', {}))
    led_changed = any(section.startswith('led_outputs') for section, _ in player_changes)
    player_changed = any(not section.startswith('led_outputs') for section, _ in player_changes)
    services = (list(UI_SERVICES) if is_ui_change else
                (['sonoscdplayer-player.service'] if player_changed else []) +
                (['sonoscdplayer-led.service'] if led_changed else []))
    return path, updated, UI_REFERENCE if is_ui_change else REFERENCE, services


def show_display_preflight(parsed, target_controller, *, interface_path=None,
                           proposed_display=None, out=print):
    """Show display-switch prerequisites without staging or changing hardware."""
    spec = importlib.util.spec_from_file_location(
        'sonos_display_preflight', ROOT / 'tools' / 'display_preflight.py')
    if spec is None or spec.loader is None:
        raise RuntimeError('display_preflight.py unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if interface_path is None:
        interface = None
        out('UNKNOWN: no interface.toml path supplied; pin audit incomplete.')
    else:
        interface, warning = module.read_interface(Path(interface_path))
        if warning:
            out(warning)
    for line in module.preflight_lines(parsed, interface, target_controller,
                                       proposed_display=proposed_display):
        out(line)


def apply_display_switch(player_path, interface_path, player_toml_text, parsed, changes, current,
                         ui_current, *, ui_path, ui_toml_text, read=input, out=print):
    """Write only [display] after the pin audit; see tools/display_switch.py."""
    if any(section != 'display' for section, _ in changes):
        raise ValueError('Apply display changes separately from other settings')
    _, updated, _, _ = plan_update(changes, current, ui_current, player_path=player_path,
                                   ui_path=ui_path, player_toml_text=player_toml_text,
                                   ui_toml_text=ui_toml_text)
    proposed = display_values(tomllib.loads(updated))
    lines = []
    show_display_preflight(parsed, proposed['controller'], interface_path=interface_path,
                           proposed_display=proposed, out=lines.append)
    for line in lines:
        out(line)
    if any(line.startswith(('  CONFLICT:', '  UNKNOWN:')) for line in lines):
        raise ValueError('Resolve the pin conflicts and unknown assignments first; nothing changed.')
    sys.path.insert(0, str(ROOT))
    from tools import display_switch
    try:
        return display_switch.switch(
            player_path, updated.encode('utf-8'), out=out,
            confirm=lambda: read('Type SWITCH to save the new display configuration: ').strip() == 'SWITCH')
    except display_switch.SwitchError as exc:
        raise ValueError(str(exc)) from exc


def load_swap():
    spec = importlib.util.spec_from_file_location('sonos_config_swap', SWAP_PATH)
    if not spec or not spec.loader:
        raise RuntimeError('config_swap.py unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ('--display-restore', '--display-keep'):
        sys.path.insert(0, str(ROOT))
        from tools.display_switch import main as display_backup
        return display_backup(['--restore' if argv[0] == '--display-restore' else '--keep', *argv[1:]])
    if argv and argv[0] == '--initial-hardware':
        sys.path.insert(0, str(ROOT))
        from tools.configure_hardware import main as initial_hardware
        return initial_hardware(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="Initial hardware: --initial-hardware --sensor yes|no [--apply]. "
                                       "After a display switch: --display-keep or --display-restore [--config PATH].")
    parser.add_argument('--config', type=Path, help='player.toml (default: installed location)')
    parser.add_argument('--ui-config', type=Path, help='ui.toml (default: same directory as player.toml)')
    parser.add_argument('--interface-config', type=Path,
                        help='interface.toml for the display pin check (default: same config directory)')
    parser.add_argument('--apply', action='store_true', help='apply after preview and explicit confirmation')
    parser.add_argument('--buffer-mib', type=int, help='explicit 16..512 MiB value for automation')
    parser.add_argument('--yes', action='store_true', help='confirm apply without a terminal (requires --apply)')
    parser.add_argument('--display-switch', action='store_true',
                        help='apply a display change in the interactive wizard (then power off and rewire)')
    args = parser.parse_args(argv)
    if args.display_switch and (not args.apply or args.yes or not sys.stdin.isatty()
                                or args.buffer_mib is not None):
        parser.error('--display-switch requires interactive --apply without --yes')
    if args.yes and not args.apply:
        parser.error('--yes requires --apply')
    if args.config is None:
        sys.path.insert(0, str(ROOT / 'src'))
        from sonoscdplayer.system.config_paths import player_config
        args.config = player_config()
    if args.apply and os.geteuid() != 0:
        parser.error('--apply requires root; run with sudo')
    try:
        player_toml_text = args.config.read_text(encoding='utf-8')
        parsed = tomllib.loads(player_toml_text)
        interface_path = args.interface_config or args.config.with_name('interface.toml')
        reference = tomllib.loads(REFERENCE.read_text(encoding='utf-8'))
        current = existing_values(parsed, reference)
        ui_path = args.ui_config or args.config.with_name('ui.toml')
        ui_toml_text = ui_path.read_text(encoding='utf-8') if ui_path.exists() else None
        ui_parsed = tomllib.loads(ui_toml_text) if ui_toml_text is not None else {}
        ui_reference = tomllib.loads(UI_REFERENCE.read_text(encoding='utf-8'))
        ui_current = existing_ui_values(ui_parsed, ui_reference)
        ram = total_ram_mib()
        recommendation = suggested_buffer(ram)
        print(f'Detected physical RAM: {ram} MiB; buffer recommendation: {recommendation} MiB (10%, capped at 512 MiB)')
        if sys.stdin.isatty():
            if args.buffer_mib is not None:
                raise ValueError('--buffer-mib is intended for non-interactive use')
            changes = interactive_choices(current, recommendation, parsed=parsed,
                                          ui_current=ui_current, interface_path=interface_path)
            if changes is None:
                print('Cancelled; nothing changed.')
                return 0
        else:
            if args.buffer_mib is None:
                raise ValueError('non-interactive use requires --buffer-mib; no implicit recommendation')
            if not LIMITS[0] <= args.buffer_mib <= LIMITS[1]:
                raise ValueError('--buffer-mib must be between 16 and 512')
            changes = pending_changes(current, {
                **current, ('streaming', 'max_buffer_mib'): args.buffer_mib})
            review(current, {**current, **changes})
        if not changes:
            print('No configuration changes selected.')
            return 0
        if ('ui', 'language') in changes:
            print('Note: the language saved on the device in ui.json takes precedence over ui.toml. '
                  'Use the device language menu to change an existing saved selection.')
        display_changed = any(section == 'display' for section, _ in changes)
        if display_changed:
            # The present [display] values (with runtime defaults) are the basis
            # the display changes are compared with, for the switch and the preview.
            current.update({('display', key): value for key, value in display_values(parsed).items()})
        if display_changed and args.display_switch:
            return apply_display_switch(args.config, interface_path, player_toml_text, parsed,
                                        changes, current, ui_current, ui_path=ui_path,
                                        ui_toml_text=ui_toml_text)
        if display_changed and args.apply:
            raise ValueError('Display changes require --display-switch; nothing changed.')
        target_config, updated, target_reference, target_services = plan_update(
            changes, current, ui_current, player_path=args.config, ui_path=ui_path,
            player_toml_text=player_toml_text, ui_toml_text=ui_toml_text)
        if not args.apply:
            if display_changed:
                print('Display preview only: no files changed. Applying is not yet supported.')
            else:
                print(f'Preview only: would update {target_config.name}; no files changed. '
                      'Rerun with --apply to install.')
            return 0
        if not args.yes:
            if not sys.stdin.isatty() or input('Type APPLY to confirm: ').strip() != 'APPLY':
                raise ValueError('changes not confirmed')
        swap = load_swap()
        with tempfile.TemporaryDirectory(prefix='sonoscdplayer-configure-') as directory:
            staged_config = Path(directory) / target_config.name
            staged_config.write_text(updated, encoding='utf-8')
            return swap.swap(target_config, staged_config,
                             services=target_services, reference=target_reference, apply=True)
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError) as exc:
        print(f'Configuration wizard: {exc}', file=sys.stderr)
        return 1
    except Exception as exc:
        if exc.__class__.__name__ == 'SwapError':
            print(f'Configuration wizard: {exc}', file=sys.stderr)
            return 1
        raise


if __name__ == '__main__':
    raise SystemExit(main())
