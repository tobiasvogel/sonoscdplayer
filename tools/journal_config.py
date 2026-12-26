#!/usr/bin/env python3
"""Keep the journald storage setting in line with player.toml.

With ``[service] persistent_log = true`` (the default) the systemd journal
is kept on the SD card, limited to ``persistent_log_max_mib``, through the
drop-in /etc/systemd/journald.conf.d/60-sonoscdplayer.conf. With false the
drop-in is removed and the operating system's default applies again (on
Raspberry Pi OS: RAM only). With --apply a change restarts journald; the
log written so far is kept.

Usage:
  journal_config.py [--player-config P] [--drop-in D] [--apply]
Exit codes: 0 done (prints "changed" or "unchanged"), 2 invalid settings.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src')]

from sonoscdplayer.system.journal_storage import (  # noqa: E402
    JOURNALD_DROP_IN, journal_storage_settings)


def bring_drop_in_in_line(drop_in, wanted_text):
    """Write or remove ``drop_in``; True if anything changed."""
    current = drop_in.read_text(encoding='utf-8') if drop_in.is_file() else None
    if current == wanted_text:
        return False
    if wanted_text is None:
        drop_in.unlink()
        return True
    drop_in.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary = tempfile.mkstemp(dir=drop_in.parent,
                                                  prefix='.sonoscdplayer-journal.')
    try:
        with os.fdopen(file_descriptor, 'w', encoding='utf-8') as stream:
            stream.write(wanted_text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, drop_in)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return True


def restart_journald(run=subprocess.run):
    """Apply the new setting; journalctl --flush moves the RAM log to the SD card."""
    run(['systemctl', 'restart', 'systemd-journald.service'], check=True)
    run(['journalctl', '--flush'], check=False)


def main(argv=None, *, restart=restart_journald):
    from sonoscdplayer.system.config_paths import player_config
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--player-config', type=Path, default=None)
    parser.add_argument('--drop-in', type=Path, default=JOURNALD_DROP_IN)
    parser.add_argument('--apply', action='store_true', help='write the drop-in (else only report)')
    args = parser.parse_args(argv)
    try:
        with open(args.player_config or player_config(), 'rb') as stream:
            settings = journal_storage_settings(tomllib.load(stream))
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        print(f'Log settings invalid: {exc}', file=sys.stderr)
        return 2
    wanted = settings.journald_drop_in_text()
    current = args.drop_in.read_text(encoding='utf-8') if args.drop_in.is_file() else None
    if current == wanted:
        print('unchanged')
        return 0
    if args.apply:
        bring_drop_in_in_line(args.drop_in, wanted)
        restart()
    print('changed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
