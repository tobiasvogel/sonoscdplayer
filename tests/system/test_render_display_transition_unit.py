"""Render the opt-in unit offline, without installing or starting services."""
from pathlib import Path

import pytest

from tools import render_runtime_units as renderer


SYSTEMD = Path(__file__).resolve().parents[2] / 'systemd'


def render(**overrides):
    args = dict(checkout='/opt/sonoscdplayer/src',
                python_venv='/opt/sonoscdplayer/.venv/bin/python', user='pi')
    return renderer.render_display_transition(SYSTEMD, **(args | overrides))


def test_one_program_tree_and_two_execution_contexts(monkeypatch):
    monkeypatch.delenv('SONOSCDPLAYER_CONFIG_DIR', raising=False)
    unit = render()
    assert 'User=root\n' in unit
    assert 'WorkingDirectory=/opt/sonoscdplayer\n' in unit
    assert ('ExecStart=/usr/bin/python3 -I -B -u '
            '/opt/sonoscdplayer/tools/display_transition_runtime.py --boot '
            '--service-user pi --trial-python /opt/sonoscdplayer/.venv/bin/python '
            '--trial-checkout /opt/sonoscdplayer\n') in unit
    assert 'Environment=SONOSCDPLAYER_CONFIG_DIR=/etc/sonoscdplayer\n' in unit
    assert 'StateDirectory=sonoscdplayer-display-transition\n' in unit
    assert 'StateDirectoryMode=0700\n' in unit
    assert 'KillMode=control-group\n' in unit
    assert 'sonoscdplayer-admin' not in unit
    assert '@SONOSCDPLAYER_' not in unit
    assert 'sonoscdplayer.target' not in unit
    assert 'sonoscdplayer-player.service' not in unit
    assert 'sonoscdplayer-web.service' not in unit


def test_custom_installation_paths(monkeypatch):
    monkeypatch.setenv('SONOSCDPLAYER_CONFIG_DIR', '/etc/custom-player')
    unit = render(checkout='/srv/player/src', python_venv='/opt/venvs/player/bin/python',
                  user='music')
    assert 'WorkingDirectory=/srv/player\n' in unit
    assert '--trial-checkout /srv/player\n' in unit
    assert '--service-user music --trial-python /opt/venvs/player/bin/python ' in unit
    assert 'Environment=SONOSCDPLAYER_CONFIG_DIR=/etc/custom-player\n' in unit


@pytest.mark.parametrize('overrides', [
    {'checkout': '/opt/player'}, {'checkout': 'relative/src'},
    {'checkout': '/opt/../player/src'}, {'checkout': '/opt/$PLAYER/src'},
    {'checkout': '/opt/"player"/src'}, {'python_venv': '/opt/python%p'},
    {'python_venv': '/opt/python\\n'}, {'python_venv': '/opt/python with space'},
    {'python_venv': 'relative/python'}, {'user': 'root'}, {'user': 'bad user'},
])
def test_invalid_unit_arguments(overrides):
    with pytest.raises(ValueError):
        render(**overrides)


def test_invalid_config_directory(monkeypatch):
    monkeypatch.setenv('SONOSCDPLAYER_CONFIG_DIR', '/etc/$PLAYER')
    with pytest.raises(ValueError):
        render()


@pytest.mark.parametrize('opt_in', [False, True])
def test_cli_only_renders_transition_when_requested(tmp_path, monkeypatch, capsys, opt_in):
    # Keep ordinary rendering independent of the experimental unit. Stub only
    # the ordinary renderer; exercise the real transition template and CLI.
    monkeypatch.setattr(renderer, 'render', lambda *a, **kw: {'ordinary.service': '[Unit]\n'})
    monkeypatch.setattr(renderer, 'check_checkout', lambda _: None)
    args = ['--repo-root', str(SYSTEMD.parent), '--output-dir', str(tmp_path / 'output'),
            '--checkout', '/opt/player/src', '--python-venv', '/opt/player/.venv/bin/python',
            '--service-user', 'pi', '--systemd-dir', str(tmp_path / 'systemd')]
    if opt_in:
        args.append('--display-transition')
    renderer.main(args)
    assert (tmp_path / 'output/ordinary.service').is_file()
    assert (tmp_path / 'output' / renderer.TRANSITION_UNIT).is_file() is opt_in
    assert not (tmp_path / 'systemd').exists()
    assert ('Display transition preview only:' in capsys.readouterr().out) is opt_in
