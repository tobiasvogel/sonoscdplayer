"""Standby: the player decides, status replies carry it, keys and events wake."""
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from sonoscdplayer.player.controller import Controller
from sonoscdplayer.player.service import serve
from sonoscdplayer.player.standby import Standby, StandbyConfig, wakes
from sonoscdplayer.player.state import PlayerState

from test_player_controller import FakePlayer, FakeServer
from test_player_service import wait_until_listening


def status(mode, disc='READY'):
    return {'player': {'mode': mode}, 'disc': {'mode': disc}}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class StandbyLogicTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.standby = Standby(StandbyConfig(idle_minutes=5), clock=self.clock)

    def at(self, minutes, state):
        self.clock.now = 1000.0 + minutes * 60
        return self.standby.evaluate(state)

    def test_idle_after_the_configured_minutes(self):
        self.assertFalse(self.at(0, status('STOPPED')))
        self.assertFalse(self.at(4.9, status('STOPPED')))
        self.assertTrue(self.at(5, status('STOPPED')))

    def test_paused_and_no_disc_count_as_idle(self):
        for mode, disc in (('PAUSED', 'READY'), ('NO_DISC', 'EMPTY'), ('ERROR', 'READY')):
            with self.subTest(mode=mode):
                self.clock.now = 0.0
                standby = Standby(StandbyConfig(idle_minutes=1), clock=self.clock)
                standby.evaluate(status(mode, disc))
                self.clock.now = 60.0
                self.assertTrue(standby.evaluate(status(mode, disc)))

    def test_playback_keeps_awake_and_the_timer_starts_when_it_ends(self):
        self.at(0, status('PLAYING'))
        self.assertFalse(self.at(30, status('PLAYING')))
        self.assertFalse(self.at(31, status('STOPPED')))       # end of the CD
        self.assertFalse(self.at(35.9, status('STOPPED')))
        self.assertTrue(self.at(36, status('STOPPED')))

    def test_mode_or_disc_change_wakes(self):
        self.at(0, status('NO_DISC', 'EMPTY'))
        self.assertTrue(self.at(10, status('NO_DISC', 'EMPTY')))
        self.assertFalse(self.at(11, status('NO_DISC', 'READING')))  # CD inserted
        self.assertFalse(self.at(16, status('STOPPED', 'READING')))
        self.assertTrue(self.at(22, status('STOPPED', 'READING')))
        self.assertFalse(self.at(23, status('STARTING')))          # played elsewhere

    def test_key_press_restarts_the_timer(self):
        self.at(0, status('STOPPED'))
        self.assertTrue(self.at(6, status('STOPPED')))
        self.standby.activity(self.clock.now)
        self.assertFalse(self.at(6, status('STOPPED')))
        self.assertFalse(self.at(10.9, status('STOPPED')))
        self.assertTrue(self.at(11.1, status('STOPPED')))

    def test_manual_standby_also_during_playback_until_a_key_or_change(self):
        self.at(0, status('PLAYING'))
        self.standby.request()
        self.assertTrue(self.at(1, status('PLAYING')))
        self.assertTrue(self.at(20, status('PLAYING')))
        self.assertFalse(self.at(21, status('STOPPED')))           # playback ended
        self.standby.request()
        self.assertTrue(self.at(22, status('STOPPED')))
        self.standby.activity(self.clock.now)
        self.assertFalse(self.at(22, status('STOPPED')))

    def test_disabled_never_sleeps(self):
        standby = Standby(StandbyConfig(enabled=False, idle_minutes=1), clock=self.clock)
        standby.evaluate(status('STOPPED'))
        standby.request()
        self.clock.now += 3600
        self.assertFalse(standby.evaluate(status('STOPPED')))

    def test_only_key_presses_and_actions_wake(self):
        for command in ('play', 'playpause', 'stop', 'next', 'previous', 'eject', 'reset',
                        'select 3', 'volume +2', 'volume -10', 'play-selected',
                        'drive-activity', 'wake', ' STOP '):
            with self.subTest(command=command):
                self.assertTrue(wakes({'command': command}))
        for request in ({'command': 'status'}, {'command': 'dashboard'},
                        {'command': 'library'}, {'command': 'get-target'},
                        {'command': 'sonos-status'}, {'command': 'standby'},
                        {'command': 'edit-metadata'}, {}, None, {'command': 3}):
            with self.subTest(request=request):
                self.assertFalse(wakes(request))

    def test_configuration(self):
        self.assertEqual(StandbyConfig.from_settings({}), StandbyConfig())
        self.assertEqual(StandbyConfig.from_settings(
            {'standby': {'enabled': False, 'idle_minutes': 30}}),
            StandbyConfig(enabled=False, idle_minutes=30))
        for section in ({'idle_minutes': 0}, {'idle_minutes': 241}, {'idle_minutes': 2.5},
                        {'enabled': 'yes'}, {'unknown': 1}):
            with self.subTest(section=section), self.assertRaises(ValueError):
                StandbyConfig.from_settings({'standby': section})
        with self.assertRaises(ValueError):
            StandbyConfig.from_settings({'standby': 5})


def rpc(path, command):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(5)
        conn.connect(path)
        conn.sendall((json.dumps({'command': command}) + '\n').encode())
        with conn.makefile('rb') as stream:
            return json.loads(stream.readline())


class StandbySocketTests(unittest.TestCase):
    def test_status_standby_and_wake_over_the_socket(self):
        speaker = FakePlayer()
        controller = Controller(PlayerState().disc_loaded((1, 2, 3)), speaker.uid,
                                '192.0.2.10', 8765, FakeServer(), verify=lambda uid: speaker)
        clock = Clock()
        standby = Standby(StandbyConfig(idle_minutes=1), clock=clock)
        with tempfile.TemporaryDirectory() as directory, \
                patch('sonoscdplayer.player.service.DashboardPublisher'):
            path = str(Path(directory) / 'control.sock')
            stop = threading.Event()
            thread = threading.Thread(target=serve, args=(controller, path), daemon=True,
                                      kwargs=dict(poll_seconds=0.02, stop_event=stop,
                                                  standby=standby))
            thread.start()
            try:
                wait_until_listening(path)
                self.assertIs(rpc(path, 'status')['state']['standby'], False)
                clock.now += 61
                self.assertIs(rpc(path, 'status')['state']['standby'], True)
                self.assertIs(rpc(path, 'wake')['state']['standby'], False)
                reply = rpc(path, 'standby')
                self.assertTrue(reply['ok'])
                self.assertIs(reply['state']['standby'], True)
                self.assertIs(rpc(path, 'status')['state']['standby'], True)
                # A playback key wakes even if the command itself is refused.
                rpc(path, 'next')
                self.assertIs(rpc(path, 'status')['state']['standby'], False)
                self.assertIn('standby', rpc(path, 'help')['commands'])
            finally:
                stop.set()
                thread.join(timeout=5)
            self.assertFalse(thread.is_alive())


if __name__ == '__main__':
    unittest.main()
