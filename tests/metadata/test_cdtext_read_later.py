"""CD-TEXT that PLAY interrupted is read later, once the player is stopped and idle."""
import itertools
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from sonoscdplayer.drive import disc_monitor as monitor_module
from sonoscdplayer.metadata.musicbrainz import DiscIdentity, LookupResult, ReleaseCandidate
from sonoscdplayer.metadata.worker import MetadataWorker
from sonoscdplayer.player.state import Mode

from disc_monitor_fakes import CDS_DISC_OK, CDS_TRAY_OPEN, FakeController, make_monitor
from test_metadata_worker import FakeToc, ManualExecutor

CDTEXT = ('available', {'TITLE': 'Disc Title', 'PERFORMER': 'Disc Artist'},
          {1: {'TITLE': 'Song One'}}, None)
IDLE = monitor_module.CDTEXT_RETRY_IDLE_SECONDS


class ReadLaterTests(unittest.TestCase):
    def setUp(self):
        self.codes = [CDS_DISC_OK]
        self.disc = SimpleNamespace(tracks=[SimpleNamespace(number=1)])
        self.monitor, _ = make_monitor(self.codes, self.disc)
        self.controller = FakeController()
        self.reads = []
        self.started, self.release = threading.Event(), threading.Event()

        def hanging(device):
            self.reads.append(device)
            self.started.set()
            self.release.wait(5)
            return CDTEXT
        self.monitor.read_cdtext = hanging
        self.assertTrue(self.monitor.poll(self.controller))     # READY, read starts
        self.assertTrue(self.started.wait(2))

    def play_interrupts(self):
        self.release.set()
        self.monitor.cancel_cdtext(read_later=True)
        self.release.clear()
        self.started.clear()

    def finish_later_read(self):
        self.assertTrue(self.started.wait(2))
        self.release.set()
        self.monitor._cdtext_thread.join(2)

    def test_play_defers_and_a_stopped_idle_player_reads_again(self):
        self.play_interrupts()
        self.assertEqual(self.monitor.loaded_cdtext[0], 'failed')   # lookup goes on without
        self.assertEqual(self.monitor.cdtext_deferred_toc, self.disc)
        self.assertFalse(self.monitor.cdtext_busy)
        # Playing: nothing happens.
        self.controller.state = self.controller.state.disc_loaded((1,))
        self.controller.state = SimpleNamespace(mode=Mode.PLAYING)
        self.assertFalse(self.monitor.retry_deferred_cdtext(self.controller, now=100))
        # Stopped, but not yet long enough.
        self.controller.state = SimpleNamespace(mode=Mode.STOPPED)
        self.assertFalse(self.monitor.retry_deferred_cdtext(self.controller, now=200))
        self.assertFalse(self.monitor.retry_deferred_cdtext(self.controller,
                                                            now=200 + IDLE - .1))
        self.assertTrue(self.monitor.retry_deferred_cdtext(self.controller, now=200 + IDLE))
        self.assertTrue(self.monitor.cdtext_busy)
        self.assertFalse(self.monitor.cdtext_pending)    # the shown titles stay meanwhile
        self.finish_later_read()
        self.assertEqual(self.monitor.loaded_cdtext, CDTEXT)
        self.assertEqual(self.monitor.take_late_cdtext(), (self.disc, CDTEXT))
        self.assertIsNone(self.monitor.take_late_cdtext())          # handed out once
        self.assertIsNone(self.monitor.cdtext_deferred_toc)
        self.assertFalse(self.monitor.retry_deferred_cdtext(self.controller, now=999))
        self.assertEqual(len(self.reads), 2)

    def test_eject_does_not_defer(self):
        self.release.set()
        self.monitor.cancel_cdtext()
        self.assertIsNone(self.monitor.cdtext_deferred_toc)

    def test_play_during_the_later_read_defers_again(self):
        self.play_interrupts()
        self.controller.state = SimpleNamespace(mode=Mode.STOPPED)
        self.monitor.retry_deferred_cdtext(self.controller, now=0)
        self.assertTrue(self.monitor.retry_deferred_cdtext(self.controller, now=IDLE))
        self.assertTrue(self.started.wait(2))
        self.monitor.loaded_cdtext = ('failed', {}, {}, 'skipped')
        self.play_interrupts()
        self.assertEqual(self.monitor.loaded_cdtext[0], 'failed')   # unchanged
        self.assertEqual(self.monitor.cdtext_deferred_toc, self.disc)
        self.assertFalse(self.monitor.cdtext_busy)
        self.assertEqual(self.monitor._cdtext_retry_attempts, 0)    # PLAY does not count

    def test_another_disc_or_a_sleeping_drive_reads_nothing(self):
        self.play_interrupts()
        self.controller.state = SimpleNamespace(mode=Mode.STOPPED)
        asleep = SimpleNamespace(idle_policy=SimpleNamespace(
            spun_down=True, wake_in_progress=False, wake_fault_latched=False))
        self.monitor.retry_deferred_cdtext(self.controller, asleep, now=0)
        self.assertFalse(self.monitor.retry_deferred_cdtext(self.controller, asleep, now=60))
        self.monitor.loaded_toc = SimpleNamespace(tracks=[])
        self.assertFalse(self.monitor.retry_deferred_cdtext(self.controller, now=0))
        self.assertIsNone(self.monitor.cdtext_deferred_toc)

    def test_a_busy_drive_is_tried_a_few_times(self):
        self.play_interrupts()
        self.controller.state = SimpleNamespace(mode=Mode.STOPPED)

        class Busy:
            def __call__(self, _device, *, blocking=False):
                return self

            def __enter__(self):
                return False

            def __exit__(self, *_):
                return False
        self.monitor.lock = Busy()
        clock = itertools.count(0.0, 10.0)     # every look at the clock: 10 s later
        original = monitor_module.time.monotonic
        monitor_module.time.monotonic = lambda: next(clock)
        try:
            now = 0.0
            for _attempt in range(monitor_module.CDTEXT_RETRY_ATTEMPTS):
                self.monitor.retry_deferred_cdtext(self.controller, now=now)
                now += IDLE
                self.assertTrue(self.monitor.retry_deferred_cdtext(self.controller, now=now))
                self.monitor._cdtext_thread.join(2)
                now += 1
        finally:
            monitor_module.time.monotonic = original
        self.monitor.retry_deferred_cdtext(self.controller, now=now)
        self.assertFalse(self.monitor.retry_deferred_cdtext(self.controller, now=now + IDLE))
        self.assertIsNone(self.monitor.cdtext_deferred_toc)

    def test_new_disc_clears_the_deferred_read(self):
        self.play_interrupts()
        self.codes[0] = CDS_TRAY_OPEN
        self.monitor.poll(self.controller)
        self.monitor.start_cdtext(self.disc)
        self.assertIsNone(self.monitor.cdtext_deferred_toc)
        self.release.set()


class BusyTests(unittest.TestCase):
    def test_start_buffer_and_drive_power_wait_for_both_reads(self):
        from sonoscdplayer.drive.disc_monitor import cdtext_busy
        self.assertFalse(cdtext_busy(Mock(cdtext_pending=False)))   # loose mocks: not busy
        self.assertTrue(cdtext_busy(SimpleNamespace(cdtext_pending=True)))
        self.assertTrue(cdtext_busy(SimpleNamespace(cdtext_pending=False,
                                                    cdtext_retry_pending=True)))


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.executor = ManualExecutor()
        lookup = Mock(return_value=LookupResult('unique', (
            ReleaseCandidate('release', 'An Album', 'An Artist', None, None, ('Track one',)),)))
        self.worker = MetadataWorker(
            cache_path=Path(self.tmp.name) / 'metadata.sqlite3',
            cover_dir=Path(self.tmp.name) / 'covers', display_supports_cover=False,
            executor=self.executor, identify=lambda toc: DiscIdentity('A' * 28, toc.label),
            lookup=lookup)

    def test_late_cdtext_looks_up_again_and_wins(self):
        toc = FakeToc('disc')
        self.worker.observe(toc, ('failed', {}, {}, 'skipped: PLAY or EJECT came first'))
        self.executor.finish(0)
        self.assertTrue(self.worker.poll(toc))
        self.assertEqual(self.worker.snapshot['album'], 'An Album')
        self.assertTrue(self.worker.late_cdtext(toc, CDTEXT))
        self.assertEqual(self.worker.snapshot['album'], 'An Album')   # stays meanwhile
        self.executor.finish(1)
        self.assertTrue(self.worker.poll(toc))
        self.assertEqual(self.worker.snapshot['album'], 'Disc Title')
        self.assertEqual(self.worker.snapshot['cdtext_status'], 'available')

    def test_late_cdtext_for_another_disc_or_without_text_is_ignored(self):
        toc = FakeToc('disc')
        self.worker.observe(toc)
        self.assertFalse(self.worker.late_cdtext(FakeToc('other'), CDTEXT))
        self.assertFalse(self.worker.late_cdtext(toc, ('absent', {}, {}, None)))
        self.assertEqual(len(self.executor.jobs), 1)


if __name__ == '__main__':
    unittest.main()
