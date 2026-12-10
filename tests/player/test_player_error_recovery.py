"""STOP in ERROR always brings the player back to a usable, stopped state."""
import unittest

from sonoscdplayer.player.controller import Controller
from sonoscdplayer.player.service import handle_command
from sonoscdplayer.player.state import PlayerState

from test_player_service import Server, Target


class Selection:
    def __init__(self):
        self.cleared = 0

    def clear(self, controller):
        self.cleared += 1


class ErrorRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.target, self.server = Target(), Server()
        self.ctrl = Controller(PlayerState().disc_loaded((1, 2, 3)), None, None, 8765, self.server,
                               verify=lambda uid: self.target, route=lambda ip: '192.0.2.44')
        self.rescans = []
        self.ctrl.rescan_disc = lambda: self.rescans.append(True)
        self.selection = Selection()

    def fail_while_playing(self, message):
        self.ctrl.state = self.ctrl.state.select(2)
        self.ctrl.play('TEST_SPEAKER')
        self.ctrl._fail(message)
        self.assertEqual(self.ctrl.state.mode.value, 'ERROR')

    def stop(self):
        return handle_command(self.ctrl, {'command': 'stop'}, self.selection)

    def test_lost_ownership_error_is_cleared_by_stop(self):
        # As after a STOP or another source in the Sonos app: our URI is gone.
        self.fail_while_playing('ownership/status check failed: RuntimeError: '
                                'ownership denied: exact URI mismatch')
        reply = self.stop()
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['state']['player']['mode'], 'STOPPED')
        self.assertEqual(self.ctrl.state.selected_track, 1)
        self.assertEqual(self.target.stops, 0)            # no Sonos write
        self.assertEqual(self.selection.cleared, 1)       # Sonos-related error
        self.assertEqual(self.rescans, [True])            # CD is read again

    def test_drive_error_keeps_the_speaker_selection(self):
        self.fail_while_playing('stream server exited while playing')
        self.assertTrue(handle_command(self.ctrl, {'command': 'reset'}, self.selection)['ok'])
        self.assertEqual(self.ctrl.state.mode.value, 'STOPPED')
        self.assertEqual(self.selection.cleared, 0)

    def test_unprovable_group_is_only_forgotten(self):
        self.fail_while_playing('Sonos status unavailable')
        member = object()
        self.ctrl._joined = {'MEMBER': member}
        self.ctrl._group_uncertain = True
        self.ctrl._group_coord = self.target
        self.ctrl._recovery_url = 'http://192.0.2.44:8765/other'
        # The group cannot be proven ours any more: recovery must not touch Sonos.
        self.ctrl.resolve_group_recovery = lambda: (_ for _ in ()).throw(
            RuntimeError('recovery blocked by unknown topology'))
        self.assertTrue(self.stop()['ok'])
        self.assertEqual(self.ctrl._joined, {})
        self.assertFalse(self.ctrl._group_uncertain)
        self.assertIsNone(self.ctrl._group_coord)
        self.assertEqual(self.target.stops, 0)
        self.assertEqual(self.ctrl.state.mode.value, 'STOPPED')

    def test_reset_never_interrupts_running_playback(self):
        self.ctrl.play('TEST_SPEAKER')
        self.assertFalse(handle_command(self.ctrl, {'command': 'reset'}, self.selection)['ok'])
        self.assertTrue(self.server.alive())
        self.assertEqual(self.target.stops, 0)


if __name__ == '__main__':
    unittest.main()
