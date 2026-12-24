"""An unreadable disc (DVD, data CD, badly scratched CD) is not read over and over."""
import unittest
from types import SimpleNamespace

from disc_monitor_fakes import FakeController, make_monitor
from sonoscdplayer.drive.disc_monitor import UNREADABLE_TOC_RETRY_DELAYS_SECONDS
from sonoscdplayer.drive.disc_startup import CDS_DISC_OK, CDS_TRAY_OPEN
from sonoscdplayer.drive.disc_state import DiscMode

AUDIO_DISC = SimpleNamespace(tracks=[SimpleNamespace(number=1), SimpleNamespace(number=2)])


def monitor_with_clock(media_codes, toc=None):
    now = [1000.0]
    monitor, counts = make_monitor(media_codes, toc)
    monitor.clock = lambda: now[0]
    return monitor, counts, now


class UnreadableDiscRetryTests(unittest.TestCase):
    def test_retries_after_the_pauses_then_stops_reading(self):
        controller = FakeController()
        monitor, counts, now = monitor_with_clock([CDS_DISC_OK])
        monitor.poll(controller)
        self.assertEqual(controller.disc_status.mode, DiscMode.UNREADABLE)
        self.assertEqual(counts['toc'], 1)
        for delay in UNREADABLE_TOC_RETRY_DELAYS_SECONDS:
            # Polls every 3 s in between read nothing.
            for _ in range(3):
                now[0] += min(3.0, delay / 4)
                monitor.poll(controller)
            reads_before = counts['toc']
            now[0] += delay
            monitor.poll(controller)
            self.assertEqual(counts['toc'], reads_before + 1)
        # All pauses used up: an hour of polling reads nothing more.
        reads = counts['toc']
        for _ in range(1200):
            now[0] += 3.0
            monitor.poll(controller)
        self.assertEqual(counts['toc'], reads)
        self.assertEqual(reads, 1 + len(UNREADABLE_TOC_RETRY_DELAYS_SECONDS))
        self.assertEqual(controller.disc_status.mode, DiscMode.UNREADABLE)

    def test_opening_the_tray_reads_the_next_disc_at_once(self):
        controller = FakeController()
        codes = [CDS_DISC_OK]
        monitor, counts, now = monitor_with_clock(codes)
        for _ in range(1 + len(UNREADABLE_TOC_RETRY_DELAYS_SECONDS)):
            monitor.poll(controller)
            now[0] += 1000.0
        reads = counts['toc']
        codes[0] = CDS_TRAY_OPEN
        monitor.poll(controller)
        self.assertEqual(controller.disc_status.mode, DiscMode.EJECTED)
        codes[0] = CDS_DISC_OK
        monitor.read_toc = lambda _device: AUDIO_DISC
        self.assertTrue(monitor.poll(controller))
        self.assertEqual(controller.disc_status.mode, DiscMode.READY)
        self.assertEqual(controller.state.track_numbers, (1, 2))
        self.assertEqual(counts['toc'], reads)   # the fake reader was replaced

    def test_stop_after_an_error_reads_the_disc_again_at_once(self):
        controller = FakeController()
        monitor, counts, now = monitor_with_clock([CDS_DISC_OK])
        for _ in range(1 + len(UNREADABLE_TOC_RETRY_DELAYS_SECONDS)):
            monitor.poll(controller)
            now[0] += 1000.0
        reads = counts['toc']
        monitor.poll(controller)
        self.assertEqual(counts['toc'], reads)
        monitor.request_rescan()
        monitor.poll(controller)
        self.assertEqual(counts['toc'], reads + 1)

    def test_a_slow_drive_that_becomes_readable_is_picked_up_by_a_retry(self):
        controller = FakeController()
        monitor, counts, now = monitor_with_clock([CDS_DISC_OK])
        monitor.poll(controller)
        self.assertEqual(controller.disc_status.mode, DiscMode.UNREADABLE)
        monitor.read_toc = lambda _device: AUDIO_DISC
        now[0] += UNREADABLE_TOC_RETRY_DELAYS_SECONDS[0]
        self.assertTrue(monitor.poll(controller))
        self.assertEqual(controller.disc_status.mode, DiscMode.READY)

    def test_unreadable_status_set_elsewhere_is_read_again_at_once(self):
        # E.g. the check right before PLAY found the disc unreadable: the
        # monitor has no failure of its own yet and reads at the next poll.
        from sonoscdplayer.drive.disc_state import DiscStatus
        controller = FakeController()
        controller.disc_status = DiscStatus(DiscMode.UNREADABLE, '/dev/sr0', error='PLAY check')
        monitor, counts, _now = monitor_with_clock([CDS_DISC_OK], AUDIO_DISC)
        self.assertTrue(monitor.poll(controller))
        self.assertEqual(counts['toc'], 1)
        self.assertEqual(controller.disc_status.mode, DiscMode.READY)


if __name__ == '__main__':
    unittest.main()
