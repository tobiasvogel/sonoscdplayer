"""Display snapshot: the service saves what it shows on SIGUSR1, the tool fetches it."""
from contextlib import redirect_stdout, redirect_stderr
import io
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

from sonoscdplayer.hardware.displays.frames import frame_to_image, image_to_frame
from sonoscdplayer.ui import display_service

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import display_snapshot as tool  # noqa: E402


def picture():
    image = Image.new('RGB', (128, 128), (0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 60, 60), fill=(255, 255, 255))
    draw.rectangle((70, 70, 120, 120), fill=(255, 0, 0))
    return image


class FrameToImageTests(unittest.TestCase):
    def test_grayscale_round_trip(self):
        image = frame_to_image(image_to_frame(picture()))
        self.assertEqual(image.mode, 'L')
        self.assertEqual(image.getpixel((30, 30)), 255)
        self.assertEqual(image.getpixel((5, 5)), 0)
        self.assertEqual(image_to_frame(image).data, image_to_frame(picture()).data)

    def test_rgb565_round_trip(self):
        image = frame_to_image(image_to_frame(picture(), color=True))
        self.assertEqual(image.mode, 'RGB')
        self.assertEqual(image.getpixel((30, 30)), (255, 255, 255))
        self.assertEqual(image.getpixel((90, 90)), (255, 0, 0))

    def test_unknown_frame(self):
        with self.assertRaises(ValueError):
            frame_to_image(SimpleNamespace(data=b'12'))


class SaveSnapshotTests(unittest.TestCase):
    def test_writes_png_with_standby_note(self):
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
            path = Path(directory) / 'display.png'
            self.assertTrue(display_service.save_snapshot(image_to_frame(picture()), path, dark=True))
            with Image.open(path) as image:
                self.assertEqual((image.size, image.text['standby']), ((128, 128), 'yes'))
            self.assertFalse(display_service.save_snapshot(None, path))
            self.assertFalse(display_service.save_snapshot(image_to_frame(picture()),
                                                           Path(directory) / 'missing' / 'x.png'))


class ServiceSignalTests(unittest.TestCase):
    def test_sigusr1_saves_what_is_shown(self):
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / 'display.png'
            timer = threading.Timer(0.5, lambda: os.kill(os.getpid(), signal.SIGUSR1))
            timer.start()
            with patch.object(display_service, 'request_status', side_effect=OSError('offline')), \
                    redirect_stdout(io.StringIO()):
                display_service.main(['--socket', str(Path(directory) / 'player.sock'),
                                      '--snapshot', str(snapshot), '--seconds', '1.2',
                                      '--splash-seconds', '0', '--refresh-ms', '200'])
            timer.join()
            with Image.open(snapshot) as image:
                self.assertEqual(image.size, (128, 128))
                self.assertIsNotNone(image.getbbox())          # the offline notice
            self.assertIs(signal.getsignal(signal.SIGUSR1), signal.SIG_DFL)


class ToolTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.snapshot = self.dir / 'display.png'

    def test_asks_the_service_and_enlarges(self):
        calls = []

        def run(command, **_kwargs):
            calls.append(command)
            frame_to_image(image_to_frame(picture())).save(self.snapshot)
            return SimpleNamespace(returncode=0, stderr='')
        output = self.dir / 'shot.png'
        with redirect_stdout(io.StringIO()) as out:
            code = tool.main(['-o', str(output), '--scale', '2'], run=run, snapshot=self.snapshot)
        self.assertEqual(code, 0)
        self.assertIn('SIGUSR1', ' '.join(calls[0]))
        with Image.open(output) as image:
            self.assertEqual(image.size, (256, 256))
        self.assertIn('shot.png', out.getvalue())

    def test_service_not_reachable(self):
        with redirect_stderr(io.StringIO()) as err:
            code = tool.main([], run=lambda *a, **k: SimpleNamespace(returncode=1, stderr='no'),
                             snapshot=self.snapshot)
        self.assertEqual(code, 1)
        self.assertIn('Cannot reach', err.getvalue())

    def test_no_picture_in_time(self):
        clock = iter(range(100))
        with redirect_stderr(io.StringIO()) as err:
            code = tool.main(['--timeout', '2'],
                             run=lambda *a, **k: SimpleNamespace(returncode=0, stderr=''),
                             snapshot=self.snapshot, sleep=lambda _s: None,
                             clock=lambda: next(clock))
        self.assertEqual(code, 1)
        self.assertIn('No picture', err.getvalue())


if __name__ == '__main__':
    unittest.main()
