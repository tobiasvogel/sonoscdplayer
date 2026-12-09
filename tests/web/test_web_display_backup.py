"""Keep/restore after a display switch: fixed root units only, no pin values."""
import json
from http.server import ThreadingHTTPServer
import subprocess
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from sonoscdplayer.web import display_backup
from sonoscdplayer.web.player_client import PlayerUnavailable
from sonoscdplayer.web.server import make_handler
from sonoscdplayer.web.state import WebPreferences

IDLE = {'ok': True, 'state': {'player': {'mode': 'STOPPED'},
                              'sonos': {'owned': False, 'group_cleanup_pending': False},
                              'stream': {'active': False}}}
PLAYING = {'ok': True, 'state': {'player': {'mode': 'PLAYING'},
                                 'sonos': {'owned': True, 'group_cleanup_pending': False},
                                 'stream': {'active': True}}}


class Systemctl:
    def __init__(self, returncode=0, show='ActiveState=inactive\nResult=success\n'):
        self.calls, self.returncode, self.show = [], returncode, show

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        assert kwargs.get('timeout')
        if cmd[1] == 'show':
            return subprocess.CompletedProcess(cmd, 0, self.show, '')
        return subprocess.CompletedProcess(cmd, self.returncode, '', 'secret detail')


@pytest.fixture
def config(tmp_path, monkeypatch):
    directory = tmp_path / 'etc'
    directory.mkdir()
    (directory / 'player.toml').write_text('[display]\ncontroller = "ssd1351"\ndc_pin = 22\n')
    monkeypatch.setenv('SONOSCDPLAYER_CONFIG_DIR', str(directory))
    return directory


def test_snapshot_without_backup(config):
    info = display_backup.snapshot(run=Systemctl())
    assert info['available'] is False and info['previous'] is None
    assert info['current'] == 'ssd1351'
    assert info['restore'] == {'running': False, 'failed': False}


def test_snapshot_with_backup_publishes_controllers_only(config):
    (config / 'player.toml.display-backup').write_text('[display]\ncontroller = "ssd1327"\ndc_pin = 25\n')
    info = display_backup.snapshot(run=Systemctl(show='ActiveState=failed\nResult=exit-code\n'))
    assert info['available'] is True and info['saved']
    assert (info['previous'], info['current']) == ('ssd1327', 'ssd1351')
    assert info['restore']['failed'] is True
    assert 'dc_pin' not in json.dumps(info) and set(info) == {
        'ok', 'available', 'saved', 'previous', 'current', 'restore', 'keep'}


def test_request_starts_only_fixed_units(config):
    run = Systemctl()
    with pytest.raises(display_backup.DisplayBackupUnavailable):
        display_backup.request('restore', run=run)
    assert run.calls == []
    (config / 'player.toml.display-backup').write_text('[display]\n')
    display_backup.request('restore', run=run)
    display_backup.request('keep', run=run)
    assert run.calls == [
        ['/usr/bin/systemctl', '--no-ask-password', '--no-block', 'start',
         'sonoscdplayer-display-backup@restore.service'],
        ['/usr/bin/systemctl', '--no-ask-password', '--no-block', 'start',
         'sonoscdplayer-display-backup@keep.service']]
    with pytest.raises(ValueError):
        display_backup.request('../other', run=run)
    with pytest.raises(display_backup.DisplayBackupUnavailable):
        display_backup.request('keep', run=Systemctl(returncode=4))


def test_player_idle_matches_configuration_swap_rule():
    assert display_backup.player_idle(IDLE)
    assert not display_backup.player_idle(PLAYING)
    assert not display_backup.player_idle({})


def serve(player, state):
    http = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(player, WebPreferences(state)))
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    return http, thread


def post(port, action):
    request = Request(f'http://127.0.0.1:{port}/api/display-backup/{action}', data=b'',
                      method='POST')
    with urlopen(request, timeout=3) as reply:
        return reply.status, json.load(reply)


def test_http_restore_refused_during_playback_and_keep_allowed(config, tmp_path, monkeypatch):
    (config / 'player.toml.display-backup').write_text('[display]\n')
    started = []
    monkeypatch.setattr(display_backup, 'request', lambda action: started.append(action))
    state = tmp_path / 'state'
    state.mkdir()

    class Player:
        reply = PLAYING

        def request(self, payload, timeout):
            assert payload == {'command': 'status'}
            if self.reply is None:
                raise PlayerUnavailable('down')
            return self.reply

    player = Player()
    http, thread = serve(player, state)
    try:
        with pytest.raises(HTTPError) as exc:
            post(http.server_port, 'restore')
        assert exc.value.code == 409
        assert started == []
        assert post(http.server_port, 'keep') == (202, {'ok': True, 'queued': True})
        player.reply = IDLE
        assert post(http.server_port, 'restore')[0] == 202
        player.reply = None  # player down: nothing to interrupt
        assert post(http.server_port, 'restore')[0] == 202
        assert started == ['keep', 'restore', 'restore']
        with pytest.raises(HTTPError) as exc:
            post(http.server_port, 'other')
        assert exc.value.code == 404
        with urlopen(f'http://127.0.0.1:{http.server_port}/api/display-backup', timeout=3) as reply:
            assert json.load(reply)['available'] is True
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=3)
