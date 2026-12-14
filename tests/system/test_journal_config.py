"""[service] persistent_log keeps the journal on the SD card through a journald drop-in."""
from pathlib import Path
import tomllib

import pytest

from sonoscdplayer.system.journal_storage import (JournalStorageSettings,
                                                  journal_storage_settings)
from tools import journal_config as tool

ROOT = Path(__file__).resolve().parents[2]
PLAYER = (ROOT / 'config/player.example.toml').read_text(encoding='utf-8')


def test_default_keeps_the_log_on_the_sd_card():
    assert journal_storage_settings({}) == JournalStorageSettings(True, 50)
    assert journal_storage_settings(tomllib.loads(PLAYER)) == JournalStorageSettings(True, 50)
    text = JournalStorageSettings(True, 80).journald_drop_in_text()
    assert 'Storage=persistent\n' in text and 'SystemMaxUse=80M\n' in text
    assert JournalStorageSettings(False, 80).journald_drop_in_text() is None


@pytest.mark.parametrize('service, message', [
    ({'persistent_log': 'yes'}, 'persistent_log'),
    ({'persistent_log_max_mib': 5}, 'persistent_log_max_mib'),
    ({'persistent_log_max_mib': True}, 'persistent_log_max_mib'),
])
def test_invalid_settings_are_named(service, message):
    with pytest.raises(ValueError, match=message):
        journal_storage_settings({'service': service})


def run(tmp_path, player_text, *extra):
    player = tmp_path / 'player.toml'
    player.write_text(player_text, encoding='utf-8')
    drop_in = tmp_path / 'journald.conf.d' / '60-sonoscdplayer.conf'
    restarts = []
    code = tool.main(['--player-config', str(player), '--drop-in', str(drop_in), *extra],
                     restart=lambda: restarts.append(1))
    return code, drop_in, restarts


def test_report_apply_and_remove(tmp_path, capsys):
    code, drop_in, restarts = run(tmp_path, PLAYER)
    assert (code, drop_in.exists(), restarts) == (0, False, [])
    assert capsys.readouterr().out == 'changed\n'
    code, drop_in, restarts = run(tmp_path, PLAYER, '--apply')
    assert code == 0 and 'Storage=persistent' in drop_in.read_text() and restarts == [1]
    code, _, restarts = run(tmp_path, PLAYER, '--apply')
    assert restarts == [] and capsys.readouterr().out.endswith('unchanged\n')
    off = PLAYER.replace('persistent_log = true', 'persistent_log = false')
    code, drop_in, restarts = run(tmp_path, off, '--apply')
    assert code == 0 and not drop_in.exists() and restarts == [1]
    code, _, restarts = run(tmp_path, off, '--apply')
    assert restarts == [] and capsys.readouterr().out.endswith('unchanged\n')


def test_invalid_settings_change_nothing(tmp_path, capsys):
    code, drop_in, restarts = run(tmp_path, PLAYER.replace('max_mib = 50', 'max_mib = 5'), '--apply')
    assert (code, drop_in.exists(), restarts) == (2, False, [])
    assert 'persistent_log_max_mib' in capsys.readouterr().err
