"""USB drive reconnect: recognizing the same drive again by its USB identity."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from sonoscdplayer.drive.usb_identity import UsbDriveId, recovered_device, usb_identity



class ReconnectTests(unittest.TestCase):
    def test_usb_serial_identity_survives_sr_renumber(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bus = root / 'bus'
            bus.mkdir()
            for key, value in [('idVendor','0e8d'),('idProduct','1836'),('serial','RC6U504')]:
                (bus/key).write_text(value)
            for name in ('sr0','sr1'):
                link = root / name / 'device'
                link.parent.mkdir()
                link.symlink_to(bus, target_is_directory=True)
            expected = UsbDriveId('0e8d','1836','RC6U504')
            self.assertEqual(usb_identity('/dev/sr0',sys_root=root), expected)
            self.assertEqual(usb_identity('/dev/sr1',sys_root=root), expected)

    def test_ambiguous_or_missing_drive_is_rejected(self):
        original = UsbDriveId('0e8d','1836','RC6U504')
        with patch('sonoscdplayer.drive.usb_identity.Path.exists',return_value=True), patch(
                'sonoscdplayer.drive.usb_identity.usb_identity',return_value=original):
            with self.assertRaisesRegex(RuntimeError,'not uniquely'):
                recovered_device(original,list_nodes=lambda:['sr0','sr1'])
        with self.assertRaises(RuntimeError):
            recovered_device(None,list_nodes=lambda:[])
