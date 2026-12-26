"""The player's reason for refusing a speaker selection reaches the display."""
import pytest

from sonoscdplayer.system.private_details import without_private_details
from sonoscdplayer.ui.menu.speakers.target_rpc_client import rejection_notice


@pytest.mark.parametrize('reason, notice', [
    ('speaker is not alone in its group', 'status.target_grouped'),
    ('member not standalone', 'status.target_grouped'),
    ('speaker is not stopped (PLAYING)', 'status.target_busy'),
    ('member has active transport', 'status.target_busy'),
    ('speaker RINCON_X1 not found exactly once (0 matches)', 'status.target_not_found'),
    ('incomplete member discovery', 'status.target_not_found'),
    ('target selection requires stopped, unowned player', 'status.target_rejected'),
])
def test_reason_becomes_a_specific_notice(reason, notice):
    assert rejection_notice(RuntimeError(f'player rejected target: {reason}')) == notice


def test_log_line_has_no_speaker_uid():
    assert (without_private_details('speaker RINCON_ABC123 not found')
            == 'speaker <speaker> not found')


@pytest.mark.parametrize('call', [
    lambda module: module.submit_playback_target('RINCON_X1', socket_path='unused'),
    lambda module: module.read_playback_target(socket_path='unused'),
    lambda module: module.reset_disc(socket_path='unused'),
])
def test_broken_player_reply_is_reported_as_runtime_error(monkeypatch, call):
    from sonoscdplayer.system.player_socket import PlayerReplyError
    from sonoscdplayer.ui.menu.speakers import target_rpc_client

    def broken_reply(*_arguments, **_keywords):
        raise PlayerReplyError('incomplete player reply')

    monkeypatch.setattr(target_rpc_client, 'request_player', broken_reply)
    with pytest.raises(RuntimeError, match='invalid player response'):
        call(target_rpc_client)
