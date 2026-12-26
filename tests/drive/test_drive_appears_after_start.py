"""A drive that appears after the player started without one is adopted."""
import contextlib
import unittest
from types import SimpleNamespace

from disc_monitor_fakes import FakeController, fake_lock
from sonoscdplayer.drive.disc_monitor import DiscMonitor
from sonoscdplayer.drive.disc_startup import CDS_DISC_OK
from sonoscdplayer.drive.disc_state import DiscMode, DiscStatus

AUDIO_DISC = SimpleNamespace(tracks=[SimpleNamespace(number=1), SimpleNamespace(number=2)])
SERIAL = ('152d', '0583', 'SERIAL-A')


class FakeUsb:
    """Which /dev/srN exist and which USB identity each one has."""
    def __init__(self):
        self.drives = {}

    def find(self):
        return tuple(sorted(self.drives))

    def identity(self, device):
        if device not in self.drives:
            raise OSError('gone')
        return self.drives[device]

    def exists(self, device):
        return device in self.drives

    def recover(self, identity):
        matches = [device for device, known in self.drives.items() if known == identity]
        if len(matches) != 1:
            raise RuntimeError('original optical drive not uniquely rediscovered')
        return matches[0]


def monitor_without_drive(usb, *, on_rebind=None, toc=AUDIO_DISC):
    return DiscMonitor(None, None, media=lambda _device: CDS_DISC_OK,
                       toc=lambda _device: toc, path_exists=usb.exists,
                       read_disc_identity=usb.identity, lock=fake_lock,
                       recover=usb.recover,
                       on_rebind=on_rebind, find_drives=usb.find)


class DriveAppearsTests(unittest.TestCase):
    def setUp(self):
        self.usb = FakeUsb()
        self.rebound = []
        self.controller = FakeController()
        self.controller.disc_status = DiscStatus(DiscMode.NO_DRIVE)
        self.monitor = monitor_without_drive(self.usb, on_rebind=self.rebound.append)

    def test_no_drive_stays_no_drive(self):
        for _ in range(3):
            self.monitor.poll(self.controller)
        self.assertEqual(self.controller.disc_status.mode, DiscMode.NO_DRIVE)
        self.assertEqual(self.rebound, [])

    def test_drive_is_adopted_on_the_second_poll_then_the_disc_is_read(self):
        self.usb.drives['/dev/sr0'] = SERIAL
        self.assertFalse(self.monitor.poll(self.controller))     # seen once: wait
        self.assertEqual(self.rebound, [])
        self.assertTrue(self.monitor.poll(self.controller))      # seen twice: adopt
        self.assertEqual(self.rebound, ['/dev/sr0'])
        self.assertEqual(self.controller.disc_status, DiscStatus(DiscMode.LOADING, '/dev/sr0'))
        self.assertTrue(self.monitor.poll(self.controller))      # normal poll: TOC
        self.assertEqual(self.controller.disc_status, DiscStatus.ready('/dev/sr0', 2))
        self.assertEqual(self.controller.state.track_numbers, (1, 2))

    def test_later_power_dip_uses_the_known_identity(self):
        self.usb.drives['/dev/sr0'] = SERIAL
        for _ in range(3):
            self.monitor.poll(self.controller)
        self.assertEqual(self.controller.disc_status.mode, DiscMode.READY)
        del self.usb.drives['/dev/sr0']                          # falls off the bus
        self.monitor.poll(self.controller)
        self.assertEqual(self.controller.disc_status.mode, DiscMode.NO_DRIVE)
        self.usb.drives['/dev/sr1'] = SERIAL                     # back under a new name
        self.monitor.poll(self.controller)
        self.assertEqual(self.controller.disc_status, DiscStatus(DiscMode.LOADING, '/dev/sr1'))
        self.assertEqual(self.rebound, ['/dev/sr0', '/dev/sr1'])
        self.monitor.poll(self.controller)
        self.assertEqual(self.controller.disc_status, DiscStatus.ready('/dev/sr1', 2))

    def test_another_drive_after_a_dip_is_not_adopted(self):
        self.usb.drives['/dev/sr0'] = SERIAL
        for _ in range(3):
            self.monitor.poll(self.controller)
        del self.usb.drives['/dev/sr0']
        self.monitor.poll(self.controller)
        self.usb.drives['/dev/sr0'] = ('152d', '0583', 'OTHER')
        for _ in range(3):
            self.monitor.poll(self.controller)
        self.assertEqual(self.controller.disc_status.mode, DiscMode.NO_DRIVE)
        self.assertEqual(self.rebound, ['/dev/sr0'])

    def test_drive_that_vanishes_before_the_second_poll_is_not_adopted(self):
        self.usb.drives['/dev/sr0'] = SERIAL
        self.monitor.poll(self.controller)
        del self.usb.drives['/dev/sr0']
        self.monitor.poll(self.controller)
        self.usb.drives['/dev/sr0'] = SERIAL
        self.assertFalse(self.monitor.poll(self.controller))      # counts again from one
        self.assertEqual(self.rebound, [])

    def test_two_drives_or_a_drive_without_serial_are_never_adopted(self):
        self.usb.drives = {'/dev/sr0': SERIAL, '/dev/sr1': ('152d', '0583', 'B')}
        for _ in range(3):
            self.monitor.poll(self.controller)
        self.usb.drives = {'/dev/sr0': None}
        with contextlib.redirect_stdout(None):
            for _ in range(3):
                self.monitor.poll(self.controller)
        self.assertEqual(self.rebound, [])
        self.assertIsNone(self.monitor.device)

    def test_failed_rebind_retries_at_a_later_poll(self):
        attempts = []

        def rebind(device):
            attempts.append(device)
            if len(attempts) == 1:
                raise RuntimeError('replacement optical device is unavailable')
        monitor = monitor_without_drive(self.usb, on_rebind=rebind)
        self.usb.drives['/dev/sr0'] = SERIAL
        for _ in range(2):
            monitor.poll(self.controller)
        self.assertIsNone(monitor.device)
        for _ in range(2):
            monitor.poll(self.controller)
        self.assertEqual(monitor.device, '/dev/sr0')
        self.assertEqual(attempts, ['/dev/sr0', '/dev/sr0'])

    def test_nothing_happens_while_playing(self):
        self.usb.drives['/dev/sr0'] = SERIAL
        self.controller.server.running = True
        for _ in range(3):
            self.assertFalse(self.monitor.poll(self.controller))
        self.assertEqual(self.rebound, [])

    def test_passive_checks_without_drive_are_harmless(self):
        self.assertFalse(self.monitor.media_removed())
        self.assertFalse(self.monitor.validate_before_play(self.controller))


if __name__ == '__main__':
    unittest.main()
