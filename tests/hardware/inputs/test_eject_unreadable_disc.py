"""EJECT also takes out a disc that cannot be read or is still loading (e.g. a DVD)."""
import contextlib
import unittest
from unittest.mock import Mock

from sonoscdplayer.drive.disc_startup import (CDS_DISC_OK, CDS_DRIVE_NOT_READY, CDS_NO_DISC,
                                              CDS_TRAY_OPEN)
from sonoscdplayer.drive.disc_state import DiscMode, DiscStatus
from sonoscdplayer.drive.eject import eject_verified_idle
from sonoscdplayer.hardware.inputs.play_button_policy import plan_eject
from sonoscdplayer.player.state import Mode, PlayerState

DEVICE = '/dev/sr9'
IDENTITY = object()


def status_reply(player_mode, disc_mode, *, owned=False, active=False):
    return {'ok': True, 'state': {
        'schema_version': 1,
        'player': {'mode': player_mode},
        'sonos': {'owned': owned, 'group_cleanup_pending': False},
        'stream': {'active': active},
        'disc': {'mode': disc_mode, 'device': DEVICE},
    }}


class IdleServer:
    device = DEVICE

    def __init__(self):
        self.running = False

    def alive(self):
        return self.running

    def is_disc_audio_reader_active(self):
        return False


class ControllerWithUnreadableDisc:
    def __init__(self, disc_mode=DiscMode.UNREADABLE):
        self.state = PlayerState()                  # no tracks: NO_DISC
        self.owned_url = None
        self.player = None
        self._joined = {}
        self._group_uncertain = False
        self.server = IdleServer()
        self.disc_status = DiscStatus(disc_mode, DEVICE, error='audio TOC: no audio tracks')
        self.display_toc = None


class MonitorWithoutToc:
    device = DEVICE
    identity = IDENTITY
    loaded_toc = None
    is_disconnected = False


@contextlib.contextmanager
def free_lock(device, *, blocking=False):
    assert device == DEVICE and blocking is False
    yield True


def eject(controller, media_codes, monitor=None):
    actuate = Mock()
    result = eject_verified_idle(
        controller, monitor or MonitorWithoutToc(), read_disc_identity=lambda _device: IDENTITY,
        lock=free_lock, media=Mock(side_effect=media_codes), actuate=actuate,
        path_exists=lambda _device: True, sleep=lambda _seconds: None)
    return result, actuate


class ButtonPolicyTests(unittest.TestCase):
    def test_unreadable_or_loading_disc_may_be_ejected(self):
        for disc_mode in ('UNREADABLE', 'LOADING'):
            for player_mode in ('NO_DISC', 'STOPPED', 'ERROR'):
                with self.subTest(disc=disc_mode, player=player_mode):
                    self.assertEqual(plan_eject(status_reply(player_mode, disc_mode)), 'eject')

    def test_still_refused_while_playing_or_without_a_disc(self):
        for reply in (status_reply('PLAYING', 'READY', owned=True, active=True),
                      status_reply('NO_DISC', 'READY'),          # inconsistent
                      status_reply('NO_DISC', 'UNREADABLE', active=True),
                      status_reply('NO_DISC', 'NO_DISC'),
                      status_reply('NO_DISC', 'EJECTED'),
                      status_reply('NO_DISC', 'NO_DRIVE')):
            with self.subTest(reply=reply['state']):
                self.assertIsNone(plan_eject(reply))


class DriveTests(unittest.TestCase):
    def test_unreadable_disc_is_ejected_and_the_tray_confirmed_open(self):
        controller = ControllerWithUnreadableDisc()
        result, actuate = eject(controller, [CDS_DISC_OK, CDS_TRAY_OPEN])
        self.assertTrue(result)
        actuate.assert_called_once_with(DEVICE)
        self.assertEqual(controller.disc_status.mode, DiscMode.EJECTED)
        self.assertEqual(controller.state, PlayerState())

    def test_loading_disc_is_ejected(self):
        controller = ControllerWithUnreadableDisc(DiscMode.LOADING)
        result, actuate = eject(controller, [CDS_DRIVE_NOT_READY, CDS_TRAY_OPEN])
        self.assertTrue(result)
        actuate.assert_called_once_with(DEVICE)

    def test_refused_when_the_drive_says_there_is_no_disc_or_the_tray_is_open(self):
        for code in (CDS_NO_DISC, CDS_TRAY_OPEN):
            with self.subTest(media=code):
                controller = ControllerWithUnreadableDisc()
                with self.assertRaisesRegex(RuntimeError, 'EJECT refused'):
                    eject(controller, [code])

    def test_refused_while_a_stream_server_runs(self):
        controller = ControllerWithUnreadableDisc()
        controller.server.running = True
        with self.assertRaisesRegex(RuntimeError, 'not fully idle'):
            eject(controller, [CDS_DISC_OK, CDS_TRAY_OPEN])

    def test_ready_disc_still_needs_its_table_of_contents(self):
        controller = ControllerWithUnreadableDisc()
        controller.state = PlayerState(Mode.STOPPED, (1,), 1)
        controller.disc_status = DiscStatus.ready(DEVICE, 1)
        with self.assertRaisesRegex(RuntimeError, 'not verified'):
            eject(controller, [CDS_DISC_OK, CDS_TRAY_OPEN])


if __name__ == '__main__':
    unittest.main()
