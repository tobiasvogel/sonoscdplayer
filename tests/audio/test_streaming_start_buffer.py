"""Start buffer: the beginning of the track is in RAM before PLAY, the CD
reader continues where it ends, and Sonos gets one seamless track."""
from contextlib import redirect_stdout
import http.client
import io
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sonoscdplayer.audio import track_http_server
from sonoscdplayer.audio.track_http_server import (CHUNK, SECTOR_BYTES, ProbeCache, TrackServer,
                                                   TrackStream, take_start_buffer)
from sonoscdplayer.audio.track_server_process import wait_for_disc_audio_reader_start

SIZE = 8 * CHUNK
# A reader that needs a moment to start, like cdparanoia, then delivers fast.
SCRIPT = (
    'import sys,time\n'
    'size,start=int(sys.argv[1]),int(sys.argv[2])\n'
    'time.sleep(0.6)\n'
    'out=sys.stdout.buffer\n'
    'for block in range(start,size,58800):\n'
    '    out.write(b"".join(bytes([f%251])*4 for f in range(block//4,min(size,block+58800)//4)))\n'
    '    out.flush()\n'
)


def pcm(start=0, end=SIZE):
    return b''.join(bytes([frame % 251]) * 4 for frame in range(start // 4, end // 4))


class StartBufferStreamTests(unittest.TestCase):
    def serve(self, preloaded):
        self.offsets = []

        def replay(command, start_offset):
            self.offsets.append(start_offset)
            return [sys.executable, '-c', SCRIPT, str(SIZE), str(start_offset)]
        patcher = patch.object(track_http_server, 'sector_replay_command', replay)
        patcher.start()
        self.addCleanup(patcher.stop)
        stream = TrackStream(SIZE, 12 * CHUNK, ['cdparanoia', '-r', '1', '-'], write_timeout=4,
                             probe_cache=ProbeCache(CHUNK), preloaded=preloaded)
        server = TrackServer(('127.0.0.1', 0), stream, 1)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.out = io.StringIO()
        with redirect_stdout(self.out):
            stream.start()
            self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))
            return server, stream

    def fetch(self, server):
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
        conn.request('GET', '/track/1.wav')
        body = conn.getresponse().read()
        conn.close()
        return body[44:]

    def test_reader_continues_after_the_buffer(self):
        server, stream = self.serve(pcm(0, 3 * CHUNK))
        started = time.monotonic()
        with redirect_stdout(io.StringIO()) as out:
            # The buffered audio is there before the reader has delivered anything.
            deadline = time.monotonic() + 2
            while stream.ring.stats['next_offset'] < 3 * CHUNK and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertLess(time.monotonic() - started, 0.5)
            body = self.fetch(server)
            stream.thread.join(5)
        self.assertEqual(body, pcm())
        self.assertEqual(self.offsets, [3 * CHUNK])          # never re-reads the start
        self.assertIsNone(stream.error)
        log = self.out.getvalue() + out.getvalue()
        self.assertIn(f'START_BUFFER bytes={3 * CHUNK}', log)
        self.assertLess(log.index('STARTUP_PCM_READY'), log.index('READER started'))

    def test_whole_track_in_the_buffer_needs_no_reader(self):
        server, stream = self.serve(pcm())
        with redirect_stdout(io.StringIO()):
            body = self.fetch(server)
            stream.thread.join(5)
        self.assertEqual(body, pcm())
        self.assertEqual(self.offsets, [])
        self.assertIn('READER end written=', self.out.getvalue())

    def test_invalid_buffers_are_refused(self):
        for preloaded, kwargs in ((pcm(0, SECTOR_BYTES + 4), {}),               # not on a sector
                                  (pcm(0, 2 * CHUNK), {'start_offset': SECTOR_BYTES}),
                                  (pcm(0, 13 * CHUNK)[:SIZE], {}),         # larger than the ring
                                  ('text', {})):
            with self.subTest(size=len(preloaded), **kwargs), self.assertRaises(ValueError):
                TrackStream(SIZE, 4 * CHUNK, ['cdparanoia', '-r', '1', '-'],
                            preloaded=preloaded, **kwargs)


class TakeStartBufferTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'start.pcm'

    def take(self, data, *, expected=SIZE, ring=12 * CHUNK):
        self.path.write_bytes(data)
        with redirect_stdout(io.StringIO()) as out:
            result = take_start_buffer(self.path, expected, ring)
        self.assertFalse(self.path.exists())                   # always taken over
        return result, out.getvalue()

    def test_usable_buffer_is_read_and_removed(self):
        self.assertEqual(self.take(pcm(0, 2 * CHUNK))[0], pcm(0, 2 * CHUNK))
        # Longer than the track (short track): only the track.
        self.assertEqual(self.take(pcm(0, SIZE) + b'\0' * SECTOR_BYTES)[0], pcm())

    def test_unusable_buffer_means_a_normal_start(self):
        for data, ring in ((b'', 12 * CHUNK), (pcm(0, SECTOR_BYTES + 4), 12 * CHUNK),
                           (pcm(0, 4 * CHUNK), 2 * CHUNK)):
            with self.subTest(size=len(data), ring=ring):
                result, out = self.take(data, ring=ring)
                self.assertEqual(result, b'')
                self.assertIn('START_BUFFER unusable', out)

    def test_missing_or_no_file(self):
        self.assertEqual(take_start_buffer(None, SIZE, CHUNK), b'')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(take_start_buffer(self.path, SIZE, CHUNK), b'')


class WaitForStartTests(unittest.TestCase):
    @staticmethod
    def output(*lines):
        lines_queue = queue.Queue()
        for line in lines:
            lines_queue.put((0, line))
        return lines_queue, SimpleNamespace(poll=lambda: None, returncode=None)

    def test_start_buffer_ends_the_wait_at_once(self):
        listening = 'Serving http://0.0.0.0:8765/track/1.wav'
        self.assertTrue(wait_for_disc_audio_reader_start(
            *self.output(listening, '[+0.0s] START_BUFFER bytes=176400'), timeout=0.1))
        self.assertFalse(wait_for_disc_audio_reader_start(
            *self.output(listening, '[+0.0s] READER started'), timeout=0.1))
        # A short track entirely in the buffer: the reader end follows at once.
        self.assertTrue(wait_for_disc_audio_reader_start(
            *self.output(listening, '[+0.0s] START_BUFFER bytes=9408',
                         '[+0.0s] READER end written=9408/9408 error=None'), timeout=0.1))
        with self.assertRaises(RuntimeError):
            wait_for_disc_audio_reader_start(*self.output('[+0.0s] START_BUFFER bytes=1'), timeout=0.1)


if __name__ == '__main__':
    unittest.main()
