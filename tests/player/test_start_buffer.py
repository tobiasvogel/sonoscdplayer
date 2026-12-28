"""Start buffer while idle: filled after a quiet moment, interrupted by every
control action, handed over only when complete and matching."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace

from sonoscdplayer.audio.table_of_contents import SECTOR_BYTES, parse_cdparanoia_query
from sonoscdplayer.player import start_buffer as sb
from sonoscdplayer.player.service import interrupts_start_buffer
from sonoscdplayer.player.state import Mode

TOC = parse_cdparanoia_query("""
track        length               begin        copy pre ch
===========================================================
  1.    15000 [03:20.00]        0 [00:00.00]    no   no  2
  2.      600 [00:08.00]    15000 [03:20.00]    no   no  2
TOTAL   15600 [03:28.00]    (audio only)
""")
OTHER_TOC = parse_cdparanoia_query("""
track        length               begin        copy pre ch
===========================================================
  1.    9000 [02:00.00]        0 [00:00.00]    no   no  2
TOTAL   9000 [02:00.00]    (audio only)
""")


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class FakeReader:
    """cdparanoia writing ``size`` bytes; ``hold`` keeps it running until killed."""

    def __init__(self, size, *, hold=False, code=0):
        self.size, self.code = size, code
        self.release = threading.Event()
        if not hold:
            self.release.set()
        self.killed = False
        self.started = threading.Event()
        self.commands = []

    def __call__(self, command, stdout, stderr):
        self.commands.append(command)
        reader = self

        class Process:
            def poll(self):
                return None if not reader.release.is_set() else reader.code

            def kill(self):
                reader.killed = True
                reader.release.set()

            def wait(self):
                reader.started.set()
                reader.release.wait(5)
                if not reader.killed:
                    stdout.write(b'\0' * reader.size)
                return -9 if reader.killed else reader.code
        return Process()


class StartBufferTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.clock = Clock()
        self.logs = []
        self.lock_free = True

    @contextmanager
    def lock(self, device, blocking):
        yield self.lock_free

    def make(self, reader):
        return sb.StartBuffer(self.dir, 20, popen=reader, clock=self.clock, lock=self.lock,
                              log=self.logs.append)

    @staticmethod
    def wanted(track=1, toc=TOC, sectors=1500):
        return sb.BufferKey('/dev/sr0', toc, track), sectors

    def fill(self, buffer, wanted):
        buffer.update(wanted)
        fill = buffer._fill
        if fill is not None:
            fill[1].join(5)

    def test_fills_after_the_quiet_moment_and_hands_over_once(self):
        reader = FakeReader(1500 * SECTOR_BYTES)
        buffer = self.make(reader)
        buffer.update(self.wanted())
        self.assertIsNone(buffer._fill)                       # still quiet
        self.clock.now += sb.QUIET_SECONDS
        self.fill(buffer, self.wanted())
        self.assertEqual(reader.commands[0][-2], '1[0:00.00]-1[0:19.74]')
        self.assertIn('ready', self.logs[-1])
        path = buffer.take(self.wanted()[0])
        self.assertEqual(path.stat().st_size, 1500 * SECTOR_BYTES)
        self.assertIsNone(buffer.take(self.wanted()[0]))     # taken: gone
        self.fill(buffer, self.wanted())                     # not refilled while ready...
        self.assertEqual(len(reader.commands), 2)             # ...but after the hand-over

    def test_other_track_at_play_frees_the_buffer(self):
        buffer = self.make(FakeReader(1500 * SECTOR_BYTES))
        self.clock.now += sb.QUIET_SECONDS
        self.fill(buffer, self.wanted())
        self.assertIsNone(buffer.take(self.wanted(track=2)[0]))
        self.assertFalse(buffer.path.exists())

    def test_interrupt_cannot_join_a_thread_before_it_starts(self):
        from unittest.mock import patch

        buffer = self.make(FakeReader(SECTOR_BYTES))
        self.clock.now += sb.QUIET_SECONDS
        start = threading.Thread.start

        def start_with_control_action(thread):
            # Only an unlocked, already visible fill can be interrupted here.
            if buffer._fill is not None and buffer._guard.acquire(blocking=False):
                buffer._guard.release()
                buffer.interrupt()
            start(thread)

        with patch.object(threading.Thread, 'start', start_with_control_action):
            self.fill(buffer, self.wanted(sectors=1))
        self.assertIsNotNone(buffer.take(self.wanted()[0]))

    def test_cancel_after_size_check_keeps_previous_track_bytes(self):
        from unittest.mock import patch

        reader = FakeReader(SECTOR_BYTES)
        buffer = self.make(reader)
        self.clock.now += sb.QUIET_SECONDS
        self.fill(buffer, self.wanted(sectors=1))
        previous = buffer.path.read_bytes()
        reader.size = 2 * SECTOR_BYTES
        stat = Path.stat

        def stat_and_cancel(path, *args, **kwargs):
            result = stat(path, *args, **kwargs)
            if path == buffer._temp:
                buffer._fill[2].set()  # interruption during the last file check
            return result

        with patch.object(Path, 'stat', stat_and_cancel):
            self.fill(buffer, self.wanted(track=2, sectors=2))
        self.assertEqual(buffer.take(self.wanted()[0]).read_bytes(), previous)

    def test_control_action_stops_the_fill_at_once(self):
        reader = FakeReader(1500 * SECTOR_BYTES, hold=True)
        buffer = self.make(reader)
        self.clock.now += sb.QUIET_SECONDS
        buffer.update(self.wanted())
        self.assertTrue(reader.started.wait(2))
        self.assertTrue(buffer.active())
        buffer.interrupt()
        self.assertTrue(reader.killed)
        self.assertFalse(buffer.active())
        self.assertIsNone(buffer.take(self.wanted()[0]))     # partial: never used
        self.assertFalse((self.dir / sb.TEMP_NAME).exists())
        # The next track starts after the quiet moment, not later.
        buffer.update(self.wanted(track=2, sectors=600))
        self.assertIsNone(buffer._fill)
        self.clock.now += sb.QUIET_SECONDS
        self.fill(buffer, self.wanted(track=2, sectors=600))
        self.assertEqual(len(reader.commands), 2)

    def test_not_idle_stops_the_fill(self):
        reader = FakeReader(1500 * SECTOR_BYTES, hold=True)
        buffer = self.make(reader)
        self.clock.now += sb.QUIET_SECONDS
        buffer.update(self.wanted())
        self.assertTrue(reader.started.wait(2))
        buffer.update(None)
        self.assertTrue(reader.killed)

    def test_incomplete_read_is_retried_only_later(self):
        reader = FakeReader(100 * SECTOR_BYTES)
        buffer = self.make(reader)
        self.clock.now += sb.QUIET_SECONDS
        self.fill(buffer, self.wanted())
        self.assertIn('not filled', self.logs[-1])
        self.fill(buffer, self.wanted())
        self.assertEqual(len(reader.commands), 1)
        self.clock.now += sb.RETRY_SECONDS
        self.fill(buffer, self.wanted())
        self.assertEqual(len(reader.commands), 2)

    def test_busy_drive_is_tried_again_shortly(self):
        reader = FakeReader(1500 * SECTOR_BYTES)
        buffer = self.make(reader)
        self.lock_free = False
        self.clock.now += sb.QUIET_SECONDS
        self.fill(buffer, self.wanted())
        self.assertEqual(reader.commands, [])
        self.lock_free = True
        self.clock.now += sb.QUIET_SECONDS
        self.fill(buffer, self.wanted())
        self.assertEqual(len(reader.commands), 1)

    def test_another_cd_frees_the_ready_buffer(self):
        buffer = self.make(FakeReader(1500 * SECTOR_BYTES))
        self.clock.now += sb.QUIET_SECONDS
        self.fill(buffer, self.wanted())
        self.assertTrue(buffer.path.exists())
        buffer.update(None)
        buffer.update(self.wanted(toc=OTHER_TOC))
        self.assertIsNone(buffer.take(self.wanted()[0]))

    def test_discard_and_leftovers(self):
        (self.dir / sb.FILE_NAME).write_bytes(b'old')
        buffer = self.make(FakeReader(1))
        self.assertFalse(buffer.path.exists())                # leftover from a crash
        buffer.discard()

    def test_helpers(self):
        self.assertEqual(sb.span(3, 75), '3[0:00.00]-3[0:00.74]')
        self.assertEqual(sb.span(3, 4500), '3[0:00.00]-3[0:59.74]')
        self.assertEqual(sb.max_seconds(16), 94)
        with self.assertRaises(ValueError):
            sb.StartBuffer(self.dir, 0)


class WantedTests(unittest.TestCase):
    def controller(self, **changes):
        state = SimpleNamespace(mode=Mode.STOPPED, selected_track=2)
        server = SimpleNamespace(device='/dev/sr0', alive=lambda: False, is_disc_audio_reader_active=lambda: False)
        controller = SimpleNamespace(
            state=state, display_toc=TOC, disc_status=SimpleNamespace(mode=SimpleNamespace(value='READY')),
            owned_url=None, player=None, server=server)
        for name, value in changes.items():
            setattr(controller, name, value)
        return controller

    def test_idle_with_a_known_disc(self):
        key, sectors = sb.wanted_buffer(self.controller(), None, None, 20)
        self.assertEqual((key.track, key.toc, sectors), (2, TOC, 600))   # short track: all of it
        _, sectors = sb.wanted_buffer(self.controller(state=SimpleNamespace(
            mode=Mode.STOPPED, selected_track=1)), None, None, 20)
        self.assertEqual(sectors, 1500)

    def test_never_while_busy_or_asleep(self):
        playing = SimpleNamespace(mode=Mode.PLAYING, selected_track=2)
        for controller, power, monitor in (
                (self.controller(state=playing), None, None),
                (self.controller(display_toc=None), None, None),
                (self.controller(owned_url='http://x'), None, None),
                (self.controller(), None, SimpleNamespace(cdtext_pending=True)),
                (self.controller(), SimpleNamespace(idle_policy=SimpleNamespace(
                    spun_down=True, wake_in_progress=False, wake_fault_latched=False)), None)):
            with self.subTest(controller=controller, power=power):
                self.assertIsNone(sb.wanted_buffer(controller, power, monitor, 20))

    def test_no_background_read_after_unacknowledged_motor_stop(self):
        from sonoscdplayer.drive.idle_policy import IdleDrivePolicy

        policy = IdleDrivePolicy()
        power = SimpleNamespace(idle_policy=policy)
        self.assertEqual(policy.idle_action(301, is_playback_active=False,
                                            is_disc_audio_reader_active=False), 'stop')
        policy.stop_result(acknowledged=False)
        self.assertIsNone(sb.wanted_buffer(self.controller(), power, None, 20))
        policy.reset_after_eject(302)
        self.assertIsNotNone(sb.wanted_buffer(self.controller(), power, None, 20))

    def test_commands_that_interrupt(self):
        for command in ('play', 'playpause', 'eject', 'stop', 'next', 'previous', 'select 4',
                        'reset', 'play-selected', ' PLAY '):
            with self.subTest(command=command):
                self.assertTrue(interrupts_start_buffer({'command': command}))
        for request in ({'command': 'status'}, {'command': 'volume +2'}, {'command': 'wake'},
                        {'command': 'drive-activity'}, {'command': 'library'}, None, {}):
            with self.subTest(request=request):
                self.assertFalse(interrupts_start_buffer(request))


if __name__ == '__main__':
    unittest.main()


class ServiceWiringTests(unittest.TestCase):
    def test_actions_interrupt_and_the_refresh_fills(self):
        import time
        from unittest.mock import patch
        from sonoscdplayer.player.controller import Controller
        from sonoscdplayer.player.service import serve
        from sonoscdplayer.player.state import PlayerState
        from test_player_controller import FakePlayer, FakeServer
        from test_player_service import wait_until_listening
        from test_standby import rpc

        class Recorder:
            seconds = 20

            def __init__(self):
                self.calls = []

            def interrupt(self):
                self.calls.append('interrupt')

            def update(self, wanted):
                self.calls.append('update')

            def active(self):
                return False
        speaker = FakePlayer()
        controller = Controller(PlayerState().disc_loaded((1, 2, 3)), speaker.uid, '192.0.2.10',
                                8765, FakeServer(), verify=lambda uid: speaker)
        recorder = Recorder()
        with tempfile.TemporaryDirectory() as directory, \
                patch('sonoscdplayer.player.service.DashboardPublisher'):
            path = str(Path(directory) / 'control.sock')
            stop = threading.Event()
            thread = threading.Thread(target=serve, args=(controller, path), daemon=True,
                                      kwargs=dict(poll_seconds=0.02, stop_event=stop,
                                                  start_buffer=recorder))
            thread.start()
            try:
                wait_until_listening(path)
                time.sleep(0.1)
                self.assertIn('update', recorder.calls)
                recorder.calls.clear()
                rpc(path, 'status')
                self.assertNotIn('interrupt', recorder.calls)
                rpc(path, 'next')
                self.assertIn('interrupt', recorder.calls)
            finally:
                stop.set()
                thread.join(timeout=5)
