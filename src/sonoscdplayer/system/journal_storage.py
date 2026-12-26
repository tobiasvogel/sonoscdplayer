"""Where the systemd journal keeps the log: on the SD card or only in RAM.

The SonosCDPlayer services log to the systemd journal (no own log files).
Raspberry Pi OS keeps the journal in RAM only, so messages written before a
crash, a power cut or a restart are lost. ``[service] persistent_log`` in
player.toml (default true) keeps it on the SD card, limited to
``persistent_log_max_mib``. tools/journal_config.py writes the journald
drop-in built here.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

JOURNALD_DROP_IN = Path('/etc/systemd/journald.conf.d/60-sonoscdplayer.conf')
DEFAULT_MAX_MIB = 50
MIN_MAX_MIB = 10
MAX_MAX_MIB = 1000


@dataclass(frozen=True)
class JournalStorageSettings:
    """``persistent_log`` and ``persistent_log_max_mib`` from ``[service]``."""
    keep_log_on_sd_card: bool = True
    max_mib_on_sd_card: int = DEFAULT_MAX_MIB

    def journald_drop_in_text(self):
        """The drop-in file, or None: then the operating system's default applies."""
        if not self.keep_log_on_sd_card:
            return None
        return ('# Written by SonosCDPlayer (tools/journal_config.py) from\n'
                '# [service] persistent_log in player.toml. Do not edit; change player.toml.\n'
                '[Journal]\n'
                'Storage=persistent\n'
                f'SystemMaxUse={self.max_mib_on_sd_card}M\n')


def journal_storage_settings(player):
    """``JournalStorageSettings`` from a parsed player.toml.

    Raises:
        ValueError: invalid settings (the message names the setting).
    """
    service = player.get('service', {}) if isinstance(player, dict) else None
    if not isinstance(service, dict):
        raise ValueError('[service] must be a table')
    keep = service.get('persistent_log', True)
    if type(keep) is not bool:
        raise ValueError('service.persistent_log must be true or false')
    max_mib = service.get('persistent_log_max_mib', DEFAULT_MAX_MIB)
    if type(max_mib) is not int or not MIN_MAX_MIB <= max_mib <= MAX_MAX_MIB:
        raise ValueError(f'service.persistent_log_max_mib must be a whole number '
                         f'from {MIN_MAX_MIB} to {MAX_MAX_MIB}')
    return JournalStorageSettings(keep, max_mib)
