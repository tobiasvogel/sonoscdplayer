#!/usr/bin/env python3
"""HTTP server that streams the CD's tracks to Sonos as WAV, from RAM.

The player starts it as a child process (see audio/track_server_process.py).
A cdparanoia process reads the track into a PCMRing; Sonos fetches
a session-scoped track URL (or a standalone ``/track/<n>.wav`` URL) and gets
a WAV header followed by the PCM. If Sonos asks
for a position that is no longer in RAM, the track is read again from the
CD at that position. A request that conflicts with an active reader gets
409. Nothing is written to disk and no Sonos command is sent from here.

TrackServer serves one track, DiscServer all tracks of the CD.
"""
from __future__ import annotations
import argparse
from collections import deque
from sonoscdplayer.system import config_paths
import re
import select
from contextlib import nullcontext
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import threading
import time
from urllib.parse import urlsplit
from sonoscdplayer.audio.table_of_contents import (PCM_BYTES_PER_SECOND, SECTOR_BYTES,
                                                   decode_toc_from_command_line, read_toc)
from sonoscdplayer.audio.track_server_process import track_stream_path
from sonoscdplayer.drive.drive_lock import drive_lock
from sonoscdplayer.audio.pcm_ring_buffer import (MAX_BUFFER_MIB, MIN_BUFFER_MIB, BufferClosed,
                                                 BufferTimeout, ConsumerRemoved, DataExpired,
                                                 PCMRing, StreamingConfig)

CHUNK = SECTOR_BYTES * 25  # 58,800 bytes, 1/3s PCM
PREBUFFER = PCM_BYTES_PER_SECOND  # one second
# Reading slower than playback. Full error correction re-reads damaged
# spots until they are certain; that can fall far below 1x, and Sonos runs
# dry within the few seconds it has buffered. The reader then continues
# from the same sector with less correction: first cdparanoia -Y (reduced),
# then -Z (none). It steps down when
#   - no data at all arrives for SLOW_READ_STALL_SECONDS, or
#   - the most recent SLOW_READ_WINDOW_SECONDS of reading time (the time
#     cdparanoia needs, not the time the ring makes the reader wait)
#     delivered less than SLOW_READ_SPEED times playback.
# The first block after a start is not watched (spin-up, seek).
SLOW_READ_STALL_SECONDS = 2.0
SLOW_READ_WINDOW_SECONDS = 5.0
SLOW_READ_SPEED = 1.0          # times playback speed
REDUCED_CORRECTION_OPTION = '-Y'
NO_CORRECTION_OPTION = '-Z'


def with_reduced_correction(command):
    """The cdparanoia command one step down: full -> -Y -> -Z (then unchanged).

    Commands of other programs (tests) stay unchanged.
    """
    if not command or command[0] != 'cdparanoia' or NO_CORRECTION_OPTION in command:
        return list(command)
    if REDUCED_CORRECTION_OPTION in command:
        return [NO_CORRECTION_OPTION if part == REDUCED_CORRECTION_OPTION else part
                for part in command]
    return [command[0], REDUCED_CORRECTION_OPTION, *command[1:]]


def correction_name(command):
    """The error correction level a cdparanoia command uses, as text for the log."""
    if NO_CORRECTION_OPTION in command:
        return 'no error correction (-Z)'
    if REDUCED_CORRECTION_OPTION in command:
        return 'reduced error correction (-Y)'
    return 'full error correction'


class SlowRead(Exception):
    """cdparanoia read slower than playback; continue with less correction."""


class ReadStalled(Exception):
    """No PCM arrived for SLOW_READ_STALL_SECONDS."""


def read_watched(stream, size: int, *, stall_seconds: float, cancelled=None) -> bytes:
    """Like read_exact, but raises ReadStalled when no data arrives for ``stall_seconds``.

    Bytes read before a stall are dropped; the caller reads again from its
    last complete block.
    """
    parts = []
    remaining = size
    while remaining > 0:
        readable_streams, _, _ = select.select([stream], [], [], stall_seconds)
        if not readable_streams:
            raise ReadStalled()
        part = stream.read(remaining)
        if part is None:
            raise BlockingIOError('PCM pipe unexpectedly reported no data')
        if not part:
            break
        parts.append(part)
        remaining -= len(part)
        if cancelled is not None and cancelled():
            break
    return b''.join(parts)

def wav_header(pcm_byte_count: int) -> bytes:
    """44-byte WAV header for ``pcm_byte_count`` bytes of 44.1 kHz 16-bit stereo PCM."""
    import struct
    return (b'RIFF' + struct.pack('<I', pcm_byte_count + 36) + b'WAVEfmt ' +
            struct.pack('<IHHIIHH', 16, 1, 2, 44100, PCM_BYTES_PER_SECOND, 4, 16) +
            b'data' + struct.pack('<I', pcm_byte_count))

class ProbeCache:
    """Bounded copy of the initial CD-DA PCM, budgeted against the ring size."""
    def __init__(self, size: int):
        if size < CHUNK or size % 4:
            raise ValueError('probe cache must hold one complete PCM chunk')
        self.prefix_bytes = bytearray(size)
        self.has_prefix = False
        self.lock = threading.Lock()

    def capture(self, offset: int, block: bytes):
        """Keep the first block of the track (Sonos often re-reads the start)."""
        if offset != 0 or len(block) < len(self.prefix_bytes):
            return
        with self.lock:
            if not self.has_prefix:
                self.prefix_bytes[:] = block[:len(self.prefix_bytes)]
                self.has_prefix = True

    def read(self):
        """The kept start of the track, or None."""
        with self.lock:
            return bytes(self.prefix_bytes) if self.has_prefix else None

    def reset(self):
        """A new track starts: forget the previous track's prefix."""
        with self.lock:
            self.has_prefix = False


class TrackStream:
    """One reading of a track: the cdparanoia process, its ring and its clients.

    A new TrackStream ("generation") replaces the old one when a track is
    read again or another track is requested.
    """

    def __init__(self, expected: int, capacity: int, command: list[str],
                 write_timeout: float = 30, initial_prebuffer_milliseconds: int = 0,
                 ring: PCMRing | None = None, start_offset: int = 0,
                 probe_cache: ProbeCache | None = None, preloaded: bytes = b''):
        if expected < 1 or expected % 4 or expected > (2**32 - 37):
            raise ValueError('Invalid WAV PCM size')
        self.expected = expected
        self.probe_cache = probe_cache
        ring_capacity = capacity - (len(probe_cache.prefix_bytes) if probe_cache is not None else 0)
        if ring_capacity < (CHUNK if probe_cache is not None else 4):
            raise ValueError('PCM RAM budget too small for probe cache')
        self.ring = ring if ring is not None else PCMRing(ring_capacity)
        if self.ring.capacity != ring_capacity:
            raise ValueError('reused ring capacity mismatch')
        self.total_ram_budget = capacity
        if (type(start_offset) is not int or not 0 <= start_offset < expected
                or start_offset % SECTOR_BYTES):
            raise ValueError('start_offset must be a sector boundary inside track')
        self.start_offset = start_offset
        # Start buffer: the beginning of the track, read before PLAY. It goes
        # into the ring at once; the CD reader continues where it ends.
        if type(preloaded) is not bytes:
            raise ValueError('preloaded PCM must be bytes')
        preloaded = preloaded[:expected]
        if preloaded and (start_offset
                          or (len(preloaded) < expected and len(preloaded) % SECTOR_BYTES)
                          or len(preloaded) > ring_capacity):
            raise ValueError('preloaded PCM must start the track, end on a sector and fit the ring')
        self.preloaded = preloaded
        self.disc_read_offset = start_offset + len(preloaded)
        self.command = list(command)
        self.write_timeout = write_timeout
        if (type(initial_prebuffer_milliseconds) is not int
                or not 0 <= initial_prebuffer_milliseconds <= 30000):
            raise ValueError("initial_prebuffer_ms must be 0..30000")
        # 0 preserves M0.9l behaviour. Never request more than the ring can hold.
        requested = (PCM_BYTES_PER_SECOND * initial_prebuffer_milliseconds // 1000) // 4 * 4
        # Clamp to the ring itself, not the total RAM budget: the probe cache is
        # carved out of that budget, and wait_ahead() rejects anything larger
        # than the ring capacity.
        self.initial_prebuffer_bytes = min(max(CHUNK, requested), ring_capacity, expected)
        self.error = None
        self.written = start_offset
        self.started = time.monotonic()
        # Pin offset 0 until first GET attaches, even if CD reads fast.
        self.anchor = self.ring.register(start_offset)
        self.lock = threading.Lock()
        self._diag_lock = threading.Lock()
        self._http_clients: dict[int, dict] = {}
        self._diag_stop = threading.Event()
        self._cancel = threading.Event()
        self._disc_audio_reader_lock = threading.Lock()
        self._disc_audio_reader = None
        self._diag_thread = None
        self._startup_ready_sent = False
        self.thread = threading.Thread(target=self._produce, daemon=True, name='cd-reader')

    def is_running(self) -> bool:
        """True while the CD reader or the diagnostics thread of this stream still runs."""
        return (self.thread.is_alive()
                or (self._diag_thread is not None and self._diag_thread.is_alive()))

    def log(self, message):
        """Log a line with the time since this stream started."""
        print(f'[+{time.monotonic()-self.started:8.3f}s] {message}', flush=True)

    def start(self):
        """Start the cdparanoia reader and the diagnostics thread."""
        self.thread.start()
        self._diag_thread = threading.Thread(target=self._diag_loop, daemon=True, name='pcm-diagnostics')
        self._diag_thread.start()

    def shutdown(self, *, timeout=4.0):
        """Bounded, idempotent teardown of the reader and diagnostic worker.

        Called when the HTTP server is closed, including after failed/aborted
        tests. Never issues a Sonos control command or writes PCM to disk.
        """
        self._diag_stop.set()
        if self.thread.ident is not None and self.thread.is_alive():
            self.cancel_orphan()
            self.thread.join(timeout=timeout)
        if self._diag_thread is not None and self._diag_thread.is_alive():
            self._diag_thread.join(timeout=min(timeout, 2.0))

    def http_begin(self, consumer_id: int, client: str):
        """Note an HTTP client that started reading (for diagnostics)."""
        with self._diag_lock:
            self._http_clients[consumer_id] = {'client': client, 'sent': 0}

    def http_sent(self, consumer_id: int, sent: int):
        """Update how many bytes a client received (for diagnostics)."""
        with self._diag_lock:
            if consumer_id in self._http_clients:
                self._http_clients[consumer_id]['sent'] = sent

    def http_end(self, consumer_id: int):
        """Forget a client that finished."""
        with self._diag_lock:
            self._http_clients.pop(consumer_id, None)

    def _diag_loop(self):
        # Periodic output continues even while producer or HTTP thread waits.
        while not self._diag_stop.wait(1.0):
            ring_diagnostics = self.ring.diagnostics
            with self._diag_lock:
                clients = [(consumer_id, dict(client_info))
                           for consumer_id, client_info in self._http_clients.items()]
            for consumer_id, client_info in clients:
                # socket writes may be buffered; 'sent' is NOT Sonos's playback position.
                # One atomic ring snapshot: use the ring reader cursor, not a
                # separately sampled HTTP write counter. This is always <=
                # capacity for a live reader and does not include in-flight chunks.
                consumer_offset = ring_diagnostics['reader_offsets'].get(consumer_id)
                if consumer_offset is None:
                    continue
                ahead = max(0, ring_diagnostics['next_offset'] - consumer_offset)
                self.log(f'DIAG client={client_info["client"]} '
                         f'producer_offset={ring_diagnostics["next_offset"]} '
                         f'http_sent={client_info["sent"]} reader_offset={consumer_offset} '
                         f'available_ahead={ahead} '
                         f'ahead_s={ahead/PCM_BYTES_PER_SECOND:.3f} '
                         f'retained={ring_diagnostics["retained_bytes"]}/'
                         f'{ring_diagnostics["capacity_bytes"]} '
                         f'producer_waits={ring_diagnostics["producer_wait_count"]} '
                         f'producer_wait_ms={ring_diagnostics["producer_wait_ms"]:.1f} '
                         f'consumer_waits={ring_diagnostics["consumer_wait_count"]} '
                         f'consumer_wait_ms={ring_diagnostics["consumer_wait_ms"]:.1f} '
                         f'consumer_wait_max_ms={ring_diagnostics["consumer_wait_max_ms"]:.1f}')
            if ring_diagnostics['finished'] and not clients:
                break

    def attach(self, offset=0):
        """Register a ring consumer at ``offset``; raises DataExpired if that data is gone."""
        with self.lock:
            consumer_id = self.ring.register(offset)  # DataExpired if requested history recycled
            if self.anchor is not None:
                self.ring.unregister(self.anchor)
                self.anchor = None
            return consumer_id

    def preempt_unstarted(self):
        """Remove HTTP readers that have not sent any PCM yet.

        Sonos abandons such requests when it moves to another queue entry
        (e.g. it loads the queue's first entry, then seeks to the selected
        one). Their handlers would otherwise wait for PCM that nobody wants
        and block the switch. Readers already streaming are left alone.
        """
        with self.lock:
            anchor = self.anchor
        with self._diag_lock:
            streaming = {consumer_id for consumer_id, client_info in self._http_clients.items()
                         if client_info['sent'] > 0}
        removed = [consumer_id for consumer_id in self.ring.consumer_ids()
                   if consumer_id != anchor and consumer_id not in streaming]
        for consumer_id in removed:
            self.ring.unregister(consumer_id)
        if removed:
            self.log(f'GET preempted readers={len(removed)} before any PCM was sent')
        return len(removed)

    def cancel_orphan(self):
        """Request cooperative reader shutdown; never start a second CD process here."""
        self._cancel.set()
        with self._disc_audio_reader_lock:
            disc_audio_reader = self._disc_audio_reader
            if disc_audio_reader is not None and disc_audio_reader.poll() is None:
                disc_audio_reader.terminate()
        self.log('READER cancellation requested: disconnected orphan')

    def _produce(self):
        if self.preloaded and not self._write_preloaded():
            return
        # A replay generation must acquire the same lock as motor keep-alive.
        # The reader owns it until its subprocess has fully exited.
        device = self.command[self.command.index('-d') + 1] if '-d' in self.command else None
        # Unit-test synthetic producers have no optical drive to coordinate.
        try:
            with (drive_lock(device) if device is not None else nullcontext()):
                self._produce_locked()
        except (OSError, ValueError) as exc:
            # Opening the drive lock can fail before _produce_locked runs.
            if self.ring.stats['finished']:
                raise
            self.error = f'{type(exc).__name__}: {exc}'
            self.ring.finish(error=self.error)
            self.log(f'READER end written={self.written}/{self.expected} error={self.error}')

    def _write_preloaded(self):
        """Put the start buffer into the ring; False if nothing is left to read."""
        start_buffer_bytes, self.preloaded = self.preloaded, b''
        try:
            for start in range(0, len(start_buffer_bytes), CHUNK):
                block = start_buffer_bytes[start:start + CHUNK]
                if self.probe_cache is not None:
                    self.probe_cache.capture(self.written, block)
                self.ring.write(block, timeout=self.write_timeout)
                self.written += len(block)
        except Exception as exc:
            # Nothing was read from the CD yet; the track cannot continue.
            error_text = f'{type(exc).__name__}: {exc}'
            self.log(f'READER end written={self.written}/{self.expected} error={error_text}')
            self.error = error_text
            self.ring.finish(error=error_text)
            return False
        self._startup_ready_sent = True
        self.log(f'START_BUFFER bytes={len(start_buffer_bytes)}')
        self.log(f'STARTUP_PCM_READY bytes={len(start_buffer_bytes)}')
        if self.written >= self.expected:
            self.log(f'READER end written={self.written}/{self.expected} error=None')
            self.ring.finish(error=None)
            return False
        return True

    # cdparanoia sometimes exits at once without any PCM, e.g. right after
    # the previous reader was stopped in the middle of a hard-to-read spot.
    # Such a start is retried after a short pause instead of failing the
    # track (Sonos would skip it within milliseconds).
    START_RETRY_DELAYS = (1.0, 2.0, 3.0)

    def _produce_locked(self):
        error_text = None
        try:
            for delay in (*self.START_RETRY_DELAYS, None):
                try:
                    while True:
                        try:
                            self._read_once()
                            break
                        except SlowRead as slow:
                            # Same position, less correction; not a failed start.
                            self.command = with_reduced_correction(self.command)
                            self.disc_read_offset = self.written
                            self.log(f'READER slower than playback ({slow}); continuing at '
                                     f'{self.written}/{self.expected} with '
                                     f'{correction_name(self.command)}')
                    return
                except EmptyRead as exc:
                    if delay is None or self._cancel.is_set():
                        raise
                    self.log(f'READER delivered no PCM ({exc}); retrying in {delay:.0f} s')
                    if self._cancel.wait(delay):
                        raise IOError('reader cancelled after client disconnect') from None
        except Exception as exc:
            error_text = f'{type(exc).__name__}: {exc}'
        finally:
            self.log(f'READER end written={self.written}/{self.expected} error={error_text}')
            self.error = error_text
            self.ring.finish(error=error_text)

    def _read_once(self):
        """Run one cdparanoia process until the track is read.

        Raises:
            EmptyRead: the process ended before delivering any PCM.
            OSError: cancelled, short or unaligned stream, reader error.
        """
        disc_audio_reader = None
        messages = deque(maxlen=5)
        drain = None
        try:
            disc_audio_reader = subprocess.Popen(
                sector_replay_command(self.command, self.disc_read_offset),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
            if getattr(disc_audio_reader, 'stderr', None) is not None:
                drain = threading.Thread(target=_keep_last_lines,
                                         args=(disc_audio_reader.stderr, messages),
                                         daemon=True, name='cd-reader-messages')
                drain.start()
            with self._disc_audio_reader_lock:
                self._disc_audio_reader = disc_audio_reader
                if self._cancel.is_set() and disc_audio_reader.poll() is None:
                    disc_audio_reader.terminate()
            self.log('READER started')
            # (seconds, bytes) of recent blocks; the first block includes spin-up.
            watch = (bool(self.command) and self.command[0] == 'cdparanoia'
                     and NO_CORRECTION_OPTION not in self.command)
            recent = deque()
            first_block = True
            while self.written < self.expected:
                if self._cancel.is_set():
                    raise IOError('reader cancelled after client disconnect')
                began = time.monotonic()
                size = min(CHUNK, self.expected - self.written)
                if watch and not first_block:
                    try:
                        block = read_watched(disc_audio_reader.stdout, size,
                                             stall_seconds=SLOW_READ_STALL_SECONDS,
                                             cancelled=self._cancel.is_set)
                    except ReadStalled:
                        if self._cancel.is_set():
                            raise IOError('reader cancelled after client disconnect') from None
                        raise SlowRead(f'no data for {SLOW_READ_STALL_SECONDS:.0f} s') from None
                else:
                    block = read_exact(disc_audio_reader.stdout, size,
                                       cancelled=self._cancel.is_set)
                took = time.monotonic() - began
                if watch and block and not first_block:
                    recent.append((took, len(block)))
                    seconds = sum(part for part, _ in recent)
                    while recent and seconds - recent[0][0] >= SLOW_READ_WINDOW_SECONDS:
                        seconds -= recent.popleft()[0]
                    amount = sum(size for _, size in recent)
                    if (seconds >= SLOW_READ_WINDOW_SECONDS
                            and amount < SLOW_READ_SPEED * PCM_BYTES_PER_SECOND * seconds
                            and self.written + len(block) < self.expected
                            and (self.written + len(block)) % SECTOR_BYTES == 0):
                        if len(block) % 4:
                            raise IOError('Unaligned PCM read')
                        if self.probe_cache is not None:
                            self.probe_cache.capture(self.written, block)
                        self.ring.write(block, timeout=self.write_timeout)
                        self.written += len(block)
                        speed = amount / seconds / PCM_BYTES_PER_SECOND
                        raise SlowRead(f'{speed:.2f}x over {seconds:.0f} s')
                first_block = first_block and not block
                if not block:
                    if self._cancel.is_set():
                        raise IOError('reader cancelled after client disconnect')
                    if self.written == self.disc_read_offset:
                        raise EmptyRead(_exit_summary(disc_audio_reader, drain, messages))
                    raise IOError(f'Short PCM stream {self.written}/{self.expected}'
                                  f' ({_exit_summary(disc_audio_reader, drain, messages)})')
                if self._cancel.is_set():
                    raise IOError('reader cancelled after client disconnect')
                if len(block) % 4:
                    raise IOError('Unaligned PCM read')
                # Do not retry on BufferTimeout: write() may have partially committed block.
                if self.probe_cache is not None:
                    self.probe_cache.capture(self.written, block)
                self.ring.write(block, timeout=self.write_timeout)
                self.written += len(block)
                read_from_disc = self.written - self.disc_read_offset
                if (not self._startup_ready_sent
                        and read_from_disc >= min(CHUNK, self.expected - self.disc_read_offset)):
                    self._startup_ready_sent = True
                    self.log(f'STARTUP_PCM_READY bytes={read_from_disc}')
            return_code = disc_audio_reader.wait(timeout=15)
            if return_code != 0:
                raise IOError(f'cdparanoia returned {return_code}')
        finally:
            if disc_audio_reader:
                if disc_audio_reader.poll() is None:
                    disc_audio_reader.terminate()
                    try: disc_audio_reader.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        disc_audio_reader.kill(); disc_audio_reader.wait()
                if disc_audio_reader.stdout: disc_audio_reader.stdout.close()
                if drain is not None:
                    drain.join(timeout=1)
                if getattr(disc_audio_reader, 'stderr', None): disc_audio_reader.stderr.close()
            with self._disc_audio_reader_lock:
                self._disc_audio_reader = None


class EmptyRead(OSError):
    """The reader process ended before delivering any PCM."""


def _keep_last_lines(pipe, lines):
    """Collect the reader's messages (stderr); only the last few are kept."""
    try:
        for line_bytes in iter(pipe.readline, b''):
            text = line_bytes.decode('utf-8', 'replace').strip()
            if text:
                lines.append(text)
    except (OSError, ValueError):
        pass


def _exit_summary(disc_audio_reader, drain, lines):
    """Exit code and last messages of a finished reader, for the log."""
    try:
        code = disc_audio_reader.wait(timeout=3)
    except subprocess.TimeoutExpired:
        code = None
    if drain is not None:
        drain.join(timeout=1)
    said = ' | '.join(lines) or 'no message'
    return f'exit {code}: {said}'


def read_exact(stream, size: int, *, cancelled=None) -> bytes:
    """Read exactly ``size`` bytes, or fewer only when the pipe reaches EOF.

    An unbuffered pipe read (``bufsize=0``) may legally return fewer bytes than
    requested, including a count that is not a multiple of the 4-byte PCM frame.
    Keep reading until the block is complete so callers never see a split frame.
    """
    parts = []
    remaining = size
    while remaining > 0:
        part = stream.read(remaining)
        if part is None:
            raise BlockingIOError('PCM pipe unexpectedly reported no data')
        if not part:
            break
        parts.append(part)
        remaining -= len(part)
        if cancelled is not None and cancelled():
            break
    return b''.join(parts)


def take_start_buffer(path, expected: int, ring_capacity: int) -> bytes:
    """Read and remove the start buffer file; b'' if there is none or it is unusable.

    The file is removed in any case, so its RAM (/run) is not held twice.
    An unusable buffer only means a start as without one.
    """
    if not path:
        return b''
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file():
            return b''
        size = path.stat().st_size
        usable = (0 < min(size, expected) <= ring_capacity
                  and (size % SECTOR_BYTES == 0 or size >= expected))
        start_buffer_bytes = path.read_bytes()[:expected] if usable else b''
    except OSError:
        start_buffer_bytes = b''
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    if not start_buffer_bytes:
        print('START_BUFFER unusable; reading from the CD as usual', flush=True)
    return start_buffer_bytes


def sector_replay_command(command: list[str], start_offset: int) -> list[str]:
    """Seek to a sector relative to the selected track; never write PCM to disk.

    A single bracketed start offset without '-' ends at the selected track end.
    A non-cdparanoia synthetic producer is kept unchanged for unit tests.
    """
    result = list(command)
    if start_offset == 0 or not result or result[0] != 'cdparanoia':
        return result
    if start_offset % SECTOR_BYTES:
        raise ValueError('sector replay requires sector boundary')
    try:
        track_argument_index = result.index('-r') + 1
        track_number = int(result[track_argument_index].split('[')[0])
    except (ValueError, IndexError) as exc:
        raise ValueError('unsupported cdparanoia invocation') from exc
    sectors = start_offset // SECTOR_BYTES
    minutes, remaining = divmod(sectors, 75 * 60)
    seconds, frames = divmod(remaining, 75)
    result[track_argument_index] = f'{track_number}[{minutes}:{seconds:02d}.{frames:02d}]'
    return result


class ReplayBusy(Exception):
    """The optical drive is still in use by a previous generation."""


class Superseded(Exception):
    """The request was overtaken by the one for the track actually wanted."""


class TrackRequestHandler(BaseHTTPRequestHandler):
    """Answers HEAD and GET for the track and cover URLs."""
    protocol_version = 'HTTP/1.1'

    def _headers(self, status, length=None, ctype=None, *, content_range=None):
        self.send_response(status)
        if ctype: self.send_header('Content-Type', ctype)
        if length is not None: self.send_header('Content-Length', str(length))
        self.send_header('Accept-Ranges', 'bytes')
        if content_range is not None: self.send_header('Content-Range', content_range)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True

    def _request_span(self):
        """Return (start, end, partial, track) in WAV bytes, or None after an error."""
        stream = self.server.stream
        stream.log(f'{self.command} received client={self.client_address[0]} '
                   f'path={self.path!r} range={self.headers.get("Range")!r} '
                   f'if_range={self.headers.get("If-Range")!r} '
                   f'available={stream.ring.stats["next_offset"]}')
        track = self.server.track_for(self.path)
        if track is None:
            self._headers(404, 0); return None
        size = self.server.size_for(track)
        if self.headers.get('If-Range') is not None:
            # We have no ETag or Last-Modified validator; do not misinterpret it.
            self._headers(400, 0); return None
        value = self.headers.get('Range')
        if value is None:
            return (0, size - 1, False, track)
        requested_range = re.fullmatch(r'bytes=(\d+)-(\d*)', value.strip())
        if not requested_range:
            self._headers(416, 0, content_range=f'bytes */{size}'); return None
        start = int(requested_range.group(1))
        end = int(requested_range.group(2)) if requested_range.group(2) else size - 1
        if start >= size or end < start:
            self._headers(416, 0, content_range=f'bytes */{size}'); return None
        return start, min(end, size - 1), True, track

    def _serve_cover(self, *, body):
        server = self.server
        if server.cover_route is None or urlsplit(self.path).path != server.cover_route:
            return False
        # Shows in the player journal whether Sonos fetches the album art at all.
        server.stream.log(f'cover {self.command} client={self.client_address[0]}')
        self.send_response(200)
        self.send_header('Content-Type', 'image/jpeg')
        self.send_header('Content-Length', str(len(server.cover_bytes)))
        self.send_header('Cache-Control', 'max-age=86400')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True
        if body:
            try:
                self.wfile.write(server.cover_bytes)
            except OSError:
                pass
        return True

    def do_HEAD(self):
        """Answer HEAD: size and type, no reader is attached."""
        if self._serve_cover(body=False):
            return
        span = self._request_span()
        if span is None: return
        start, end, partial, track = span
        # HEAD never starts or switches a CD read.
        self._headers(206 if partial else 200, end - start + 1, 'audio/wav',
                      content_range=f'bytes {start}-{end}/{self.server.size_for(track)}' if partial else None)

    def do_GET(self):
        """Answer GET: WAV header and PCM, with Range support."""
        if self._serve_cover(body=True):
            return
        span = self._request_span()
        if span is None: return
        start, end, partial, track = span
        size = self.server.size_for(track)
        # A Sonos reconnect typically probes the beginning with a plain GET,
        # immediately disconnects after CHUNK, then issues a seeked Range GET.
        # Serve that probe from an explicitly budgeted RAM prefix without a CD
        # restart. This short-body response is Sonos-specific, not a complete
        # general-purpose HTTP 200 transfer; disabled after one such probe.
        if not partial and track == self.server.track and self.server.try_cached_probe(self):
            return
        # WAV starts with a 44-byte header; the ring offsets address PCM only.
        pcm_start = max(0, start - 44)
        aligned = pcm_start - pcm_start % 4
        try:
            stream, consumer_id = self.server.acquire_get(aligned, track)
        except Superseded:
            # Sonos has already moved on to the selected track; nothing to answer.
            self.server.stream.log(f'GET dropped: {self.path} superseded by the selected track')
            self.close_connection = True
            return
        except ReplayBusy:
            self.server.stream.log('GET reject: old generation still active; no concurrent CD reread')
            self._headers(409, 0)
            return
        sent = 0
        disconnected = False
        complete = False
        stream.http_begin(consumer_id, self.client_address[0])
        try:
            header = wav_header(stream.expected)
            prefix = header[start:min(end + 1, 44)] if start < 44 else b''
            pcm_end = max(0, end + 1 - 44)
            pcm_remaining = max(0, pcm_end - pcm_start)
            if pcm_remaining:
                # Offset may be unaligned; consume at most three excess bytes
                # from the aligned ring cursor, then slice the response body.
                skip = pcm_start - aligned
                want = min(stream.initial_prebuffer_bytes, stream.expected - aligned)
                want = max(4, ((want + 3) // 4) * 4)
                stream.log(f'GET prebuffer target={want} bytes offset={aligned}')
                stream.ring.wait_ahead(consumer_id, want, timeout=stream.write_timeout + 5)
                first = stream.ring.read(consumer_id, min(CHUNK, stream.expected - aligned),
                                         timeout=stream.write_timeout + 5)
                if not first:
                    self._headers(503, 0); return
                first = first[skip:skip + pcm_remaining]
            else:
                first = b''
            self._headers(206 if partial else 200, end - start + 1, 'audio/wav',
                          content_range=f'bytes {start}-{end}/{size}' if partial else None)
            if prefix: self.wfile.write(prefix)
            if first: self.wfile.write(first)
            sent = len(first)
            stream.http_sent(consumer_id, sent)
            stream.log(f'GET first PCM sent={sent} range_start={start}')
            while sent < pcm_remaining:
                # The ring reader always consumes complete PCM frames.
                remaining = pcm_remaining - sent
                amount = min(CHUNK, ((remaining + 3)//4)*4)
                pcm_bytes = stream.ring.read(consumer_id, amount, timeout=stream.write_timeout + 5)
                if not pcm_bytes: break
                pcm_bytes = pcm_bytes[:remaining]
                self.wfile.write(pcm_bytes)
                sent += len(pcm_bytes)
                stream.http_sent(consumer_id, sent)
            stream.log(f'GET end sent={sent}/{pcm_remaining} wav_range={start}-{end}')
            complete = sent >= pcm_remaining and end == size - 1
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError) as exc:
            disconnected = True
            stream.log(f'GET disconnect sent={sent}: {type(exc).__name__}')
        except ConsumerRemoved:
            disconnected = True
            stream.log(f'GET dropped sent={sent}: another track was requested')
        except (BufferClosed, BufferTimeout, DataExpired) as exc:
            stream.log(f'GET stream error sent={sent}: {type(exc).__name__}: {exc}')
        finally:
            stream.http_end(consumer_id)
            stream.ring.unregister(consumer_id)
            self.server.release_get(stream, disconnected, complete=complete)

MAX_COVER_BYTES = 2_000_000


def load_cover(path):
    """(route, bytes) for a cached cover file, or (None, None)."""
    from sonoscdplayer.sonos.track_metadata import cover_route
    route = cover_route(path)
    if route is None:
        return None, None
    try:
        with open(path, 'rb') as handle:
            cover_bytes = handle.read(MAX_COVER_BYTES + 1)
    except OSError:
        return None, None
    if not cover_bytes or len(cover_bytes) > MAX_COVER_BYTES:
        return None, None
    return route, cover_bytes


class TrackServer(ThreadingHTTPServer):
    """Serves one track in the current session (plus the optional cover)."""
    daemon_threads = True
    allow_reuse_address = True
    ORPHAN_GRACE_SECONDS = 0.75

    def __init__(self, addr, stream, track, cover=None, *, session_id=None):
        self.stream = stream
        self.track = track
        self.session_id = session_id
        self.route = track_stream_path(track, session_id=self.session_id)
        # Optional album art for Sonos: one JPEG, read once, served read-only.
        self.cover_route, self.cover_bytes = load_cover(cover)
        self._stream_generation_lock = threading.Lock()
        self._stream_generation = 1
        # Generations whose reader may still run; server_close() stops them.
        self._running_streams = [stream]
        self._probe_used = False
        self._orphan_timer = None
        super().__init__(addr, TrackRequestHandler)

    def track_for(self, path):
        """Track number a request path addresses, or None (404)."""
        return self.track if urlsplit(path).path == self.route else None

    def size_for(self, track):
        """WAV size (header + PCM) of the track."""
        return self.stream.expected + 44

    def server_close(self):
        """Release all replay generations, not only the current one."""
        with self._stream_generation_lock:
            self._clear_orphan_timer()
        try:
            for stream in self._running_streams:
                stream.shutdown()
        finally:
            super().server_close()

    def _remember_running_stream_locked(self, new_stream):
        """Keep ``new_stream`` for server_close() and forget generations that ended.

        Caller holds the generation lock. A generation whose reader and
        diagnostics have stopped needs no shutdown; keeping every one of them
        until the end of playback only collected objects (many after a long CD
        with pauses).
        """
        self._running_streams = [stream for stream in self._running_streams
                                 if stream.is_running()]
        self._running_streams.append(new_stream)

    def try_cached_probe(self, handler):
        """Answer Sonos' first short probe from the kept start of the track, if possible."""
        with self._stream_generation_lock:
            stream = self.stream
            cache = stream.probe_cache
            if cache is None or self._probe_used:
                return False
            state = stream.ring.stats
            if state['oldest_offset'] == 0:
                return False
            prefix = cache.read()
            if prefix is None:
                return False
            self._probe_used = True
        # Do not lie about the WAV file's Content-Length. Sonos is known to
        # disconnect this probe after 58,800 PCM bytes; intentionally closing
        # it after that chunk is an experimental compatibility optimization.
        handler._headers(200, stream.expected + 44, 'audio/wav')
        try:
            handler.wfile.write(wav_header(stream.expected))
            handler.wfile.write(prefix)
            stream.log(f'GET cached-prefix probe sent={len(prefix)} no CD reread')
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            stream.log('GET cached-prefix probe disconnected')
        return True

    def _clear_orphan_timer(self):
        # Caller holds _stream_generation_lock. Cancel is also safe after firing.
        if self._orphan_timer is not None:
            self._orphan_timer.cancel()
            self._orphan_timer = None

    def _expire_orphan(self, stream: TrackStream):
        # A reconnect and the delayed cancellation are serialized by the same
        # generation lock. Never cancel a replacement or an attached reader.
        with self._stream_generation_lock:
            if stream is not self.stream or stream.ring.stats['readers'] != 0:
                return
            self._orphan_timer = None
            if stream.thread.is_alive():
                stream.cancel_orphan()

    def release_get(self, stream: TrackStream, disconnected: bool, complete: bool = False):
        """Allow a brief HTTP reconnect before cancelling the orphaned CD read.

        Sonos may reset a probe GET and immediately reconnect. Keep the
        bounded ring producer alive for a short grace period, but cancel it if
        no new HTTP reader attaches. No Sonos actions are performed here.
        """
        if not disconnected:
            return
        with self._stream_generation_lock:
            if stream is not self.stream or stream.ring.stats['readers'] != 0:
                return
            if stream.thread.is_alive():
                self._schedule_orphan_locked(stream)

    def _schedule_orphan_locked(self, stream):
        self._clear_orphan_timer()
        timer = threading.Timer(self.ORPHAN_GRACE_SECONDS,
                                self._expire_orphan, args=(stream,))
        timer.daemon = True
        self._orphan_timer = timer
        timer.start()
        stream.log('GET disconnect: grace period for HTTP reconnect')

    def acquire_get(self, offset=0, track=None):
        """Atomically attach a GET or schedule one SEQUENTIAL reread.

        Never start another optical reader while the existing producer is alive
        or any active HTTP cursor still exists. A HEAD never starts a reader.
        """
        with self._stream_generation_lock:
            return self._acquire_locked(offset)

    def _acquire_locked(self, offset):
        """acquire_get with the generation lock already held."""
        current = self.stream
        # A cancelled/failed producer may still have offset 0 retained.
        # Never attach a fresh GET to its terminally closed ring: a Sonos
        # reconnect would receive BufferClosed rather than a new stream.
        terminal_error = current._cancel.is_set() or (current.ring.stats['finished'] and current.error is not None)
        if not terminal_error:
            try:
                consumer_id = current.attach(offset)
            except DataExpired:
                pass
            else:
                self._clear_orphan_timer()
                return current, consumer_id
        # A read-ahead that failed before any GET attached (typically a
        # full ring while Sonos still plays from its own buffer) only holds
        # its offset-0 anchor. Drop it, so the request rereads or continues
        # instead of being refused for good with 409.
        if terminal_error and current.anchor is not None:
            with current.lock:
                current.ring.unregister(current.anchor)
                current.anchor = None
            current.log('GET after failed read-ahead: anchor released')
        # The old anchor exists only before the first GET; an expired
        # beginning implies it was removed. Count readers under ring lock.
        state = current.ring.stats
        if state['readers'] != 0:
            raise ReplayBusy()
        # The final HTTP bytes can be sent slightly before cdparanoia exits.
        # Allow a brief grace period for cleanup, but never overlap readers.
        current.thread.join(timeout=2.0)
        if current.thread.is_alive() or not current.ring.stats['finished']:
            raise ReplayBusy()
        self._clear_orphan_timer()
        # Stop old diagnostics and REUSE the same bytearray. No second PCM
        # allocation exists even transiently during an HTTP retry.
        current._diag_stop.set()
        continued = self._continue_locked(current, offset, current.ring.stats)
        if continued is not None:
            return continued
        # Only resume from a sector boundary, preserving exact WAV byte
        # positions by starting the ring at the corresponding PCM offset.
        # A full GET always restarts at sector zero.
        seek_offset = ((offset // SECTOR_BYTES) * SECTOR_BYTES
                       if current.command and current.command[0] == 'cdparanoia' else 0)
        current.ring.reset_for_replay(seek_offset)
        replacement = TrackStream(current.expected, current.total_ram_budget,
                             list(current.command), current.write_timeout,
                             current.initial_prebuffer_bytes * 1000 // PCM_BYTES_PER_SECOND,
                             ring=current.ring, start_offset=seek_offset, probe_cache=current.probe_cache)
        # Pin offset zero BEFORE starting cdparanoia, preventing start races.
        consumer_id = replacement.attach(offset)
        self.stream = replacement
        self._remember_running_stream_locked(replacement)
        self._stream_generation += 1
        self._probe_used = False
        replacement.log(f'REPLAY generation={self._stream_generation} '
                        f'sector_seek_pcm={seek_offset} sequential CD reread')
        replacement.start()
        return replacement, consumer_id

    def _continue_locked(self, current, offset, state):
        """After a pause: serve what is still in RAM, read on from where the
        stopped reader ended. None if that is not possible.

        Sonos drops the connection during a longer pause; the reader is then
        stopped. On resume the requested position is often still in the ring,
        so neither a reread from the track start nor a second copy is needed.
        """
        resume_at = state['next_offset']
        if not (state['oldest_offset'] <= offset <= resume_at < current.expected):
            return None
        if resume_at % SECTOR_BYTES or not current.command or current.command[0] != 'cdparanoia':
            return None
        current.ring.reopen()
        replacement = TrackStream(current.expected, current.total_ram_budget,
                             list(current.command), current.write_timeout,
                             current.initial_prebuffer_bytes * 1000 // PCM_BYTES_PER_SECOND,
                             ring=current.ring, start_offset=resume_at,
                             probe_cache=current.probe_cache)
        consumer_id = replacement.attach(offset)
        self.stream = replacement
        self._remember_running_stream_locked(replacement)
        self._stream_generation += 1
        self._probe_used = False
        replacement.log(f'CONTINUE generation={self._stream_generation} '
                        f'from_ram={state["oldest_offset"]}-'
                        f'{resume_at} reader_offset={offset} cd_from_pcm={resume_at}')
        replacement.start()
        return replacement, consumer_id


class DiscServer(TrackServer):
    """All tracks of one CD under /track/<n>.wav.

    Still one CD reader at a time and one PCM ring (the configured budget):
    a request for another track waits until no HTTP client reads the current
    one, then becomes a new generation on the same ring. When a track has
    been read completely and fully delivered, the next one is read ahead so
    Sonos finds it ready. HEAD never starts a reader.
    """
    SWITCH_WAIT_SECONDS = 20.0
    SWITCH_POLL_SECONDS = 0.05
    RANGE_RESTART_MIN_AHEAD_BYTES = 30 * PCM_BYTES_PER_SECOND
    # When the queue becomes the source, Sonos first requests the queue's
    # current entry (often track 1) and only then seeks to the selected
    # track. Such an early request for another track waits this long for
    # the selected one instead of stopping the reader that is just spinning
    # up the drive.
    START_GUARD_SECONDS = 5.0

    def __init__(self, addr, stream, track, *, tracks, command_for, cover=None,
                 session_id=None):
        if track not in tracks:
            raise ValueError('start track not on the disc')
        self.tracks = dict(tracks)          # track number -> PCM bytes
        self.command_for = command_for      # track number -> reader command
        self._start_track = track
        self._first_get_pending = True      # no GET has attached yet
        self._start_served = False          # the selected track has been requested
        self._range_reconnect = None
        super().__init__(addr, stream, track, cover=cover, session_id=session_id)

    def _clear_orphan_timer(self):
        super()._clear_orphan_timer()
        self._range_reconnect = None

    def _schedule_orphan_locked(self, stream):
        # Start the admission window before the timer can start running.
        # The base scheduler clears the old candidate, so publish afterwards.
        disconnected_at = time.monotonic()
        super()._schedule_orphan_locked(stream)
        self._range_reconnect = (stream, self._stream_generation, self.track, disconnected_at)

    def _restart_far_range_locked(self, offset, track):
        """Cancel an orphaned sequential read only for a distant reconnect."""
        current = self.stream
        candidate = self._range_reconnect
        if candidate is None:
            return
        # Consume the candidate on admission, even if the request is nearby.
        self._range_reconnect = None
        previous, stream_generation, previous_track, disconnected_at = candidate
        if (previous is not current or stream_generation != self._stream_generation
                or previous_track != self.track or track != self.track
                or time.monotonic() - disconnected_at >= self.ORPHAN_GRACE_SECONDS
                or not current.thread.is_alive() or current._cancel.is_set()
                or not current.command or current.command[0] != 'cdparanoia'):
            return
        state = current.ring.stats
        if (state['readers'] or state['finished'] or not 0 < offset < current.expected
                or offset - state['next_offset'] < self.RANGE_RESTART_MIN_AHEAD_BYTES):
            return
        # Validate the command before stopping a potentially useful producer.
        seek = offset // SECTOR_BYTES * SECTOR_BYTES
        try:
            sector_replay_command(current.command, seek)
        except ValueError:
            return
        self._clear_orphan_timer()
        current.log(f'RANGE reconnect restart reader_offset={offset} '
                    f'producer_offset={state["next_offset"]} sector_seek_pcm={seek}')
        current.cancel_orphan()
        current.thread.join(timeout=2.0)
        if current.thread.is_alive() or not current.ring.stats['finished']:
            raise ReplayBusy()
        # _acquire_locked handles the cancelled generation with the existing
        # sequential replay/continuation logic and reuses the PCM allocation.

    def track_for(self, path):
        """Track number on this disc and in this session, or None."""
        prefix = self.route.rsplit('/', 1)[0]
        track_path_match = re.fullmatch(re.escape(prefix) + r'/(\d{1,2})\.wav', urlsplit(path).path)
        if track_path_match is None:
            return None
        track = int(track_path_match.group(1))
        return track if track in self.tracks else None

    def size_for(self, track):
        """WAV size (header + PCM) of the track."""
        return self.tracks[track] + 44

    def acquire_get(self, offset=0, track=None):
        # Check and attach under ONE lock hold: a request for another track
        # must never switch the ring between the check and the attach.
        """Reader for a GET of ``track`` at ``offset``; switches the ring to that track if needed.

        Raises:
            Superseded: Sonos already moved on to the selected start track.
            ReplayBusy: the switch did not happen in time (answered with 409).
        """
        deadline = time.monotonic() + self.SWITCH_WAIT_SECONDS
        guard_until = time.monotonic() + self.START_GUARD_SECONDS
        with self._stream_generation_lock:
            early = self._first_get_pending and track is not None and track != self._start_track
        while True:
            with self._stream_generation_lock:
                if early and self._start_served:
                    raise Superseded()           # Sonos went on to the selected track
                if track is None or track == self.track:
                    self._first_get_pending = False
                    if track == self._start_track:
                        self._start_served = True
                    self._restart_far_range_locked(offset, track)
                    return self._acquire_locked(offset)
                if early and time.monotonic() < guard_until:
                    stream = None                # give the selected track a moment
                else:
                    self._first_get_pending = False
                    stream = self._switch_locked(track, offset)
                if stream is not None:
                    consumer_id = stream.attach(offset)
                    stream.start()
                    return stream, consumer_id
            if time.monotonic() >= deadline:
                raise ReplayBusy()
            time.sleep(self.SWITCH_POLL_SECONDS)

    def release_get(self, stream, disconnected, complete=False):
        """A GET ended; after a complete track, wait briefly for cdparanoia to exit."""
        super().release_get(stream, disconnected, complete=complete)
        if disconnected or not complete:
            return
        # The last bytes can leave before cdparanoia has exited: wait briefly.
        if stream.thread.ident is not None:
            stream.thread.join(timeout=3.0)
        with self._stream_generation_lock:
            following = self._next_track(self.track)
            state = stream.ring.stats
            if (stream is not self.stream or following is None or state['readers'] != 0
                    or not state['finished'] or stream.error is not None):
                return
            ahead = self._switch_locked(following, 0)
            if ahead is not None:
                ahead.log(f'PREFETCH track={following} after complete delivery')
                ahead.start()

    def _next_track(self, track):
        later = sorted(track_number for track_number in self.tracks if track_number > track)
        return later[0] if later else None

    def _switch_locked(self, track, offset):
        """New generation for ``track`` on the same ring, or None while busy.

        Caller holds the generation lock. Never overlaps two CD readers.
        """
        current = self.stream
        current.preempt_unstarted()
        anchored = 1 if current.anchor is not None else 0
        if current.ring.stats['readers'] - anchored > 0:
            return None                      # an HTTP client still reads it
        if current.anchor is not None:
            with current.lock:
                current.ring.unregister(current.anchor)
                current.anchor = None
        if current.thread.ident is None:
            current.ring.finish(error='superseded before start')
        elif current.thread.is_alive():
            current.cancel_orphan()
            current.thread.join(timeout=3.0)
            if current.thread.is_alive():
                return None
        current._diag_stop.set()
        self._clear_orphan_timer()
        seek = ((offset // SECTOR_BYTES) * SECTOR_BYTES
                if current.command and current.command[0] == 'cdparanoia' else 0)
        if seek >= self.tracks[track]:
            seek = 0
        current.ring.reset_for_replay(seek)
        if current.probe_cache is not None:
            current.probe_cache.reset()
        stream = TrackStream(self.tracks[track], current.total_ram_budget, self.command_for(track),
                             current.write_timeout,
                             current.initial_prebuffer_bytes * 1000 // PCM_BYTES_PER_SECOND,
                             ring=current.ring, start_offset=seek, probe_cache=current.probe_cache)
        self.stream = stream
        self._remember_running_stream_locked(stream)
        self.track = track
        self.route = track_stream_path(track, session_id=self.session_id)
        self._stream_generation += 1
        self._probe_used = False
        stream.log(f'SWITCH track={track} generation={self._stream_generation} '
                   f'sector_seek_pcm={seek}')
        return stream


def cdparanoia_command(device, track):
    """The cdparanoia command that reads one track as raw PCM to stdout."""
    return ['cdparanoia', '-q', '-d', device, '-r', str(track), '-']


def main():
    """Command line used by the player to start the server."""
    from sonoscdplayer.system import stack_dump
    stack_dump.enable('server')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', default='/dev/sr1')
    parser.add_argument('--track', type=int, default=1)
    parser.add_argument('--config', default=str(config_paths.player_config()))
    parser.add_argument('--max-buffer-mib', type=int, default=None,
                        help='validated playback setting passed by the player service')
    parser.add_argument('--bind', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--session-id', default=None,
                        help='32 lowercase hex characters; omit for standalone track URLs')
    parser.add_argument('--write-timeout', type=float, default=30)
    parser.add_argument('--initial-prebuffer-ms', type=int, default=0,
                        help='PCM to buffer before the first WAV byte is sent; 0 = start at once')
    parser.add_argument('--cover', default=None,
                        help='cached album-art JPEG to offer Sonos under /cover/<name>')
    parser.add_argument('--disc', action='store_true',
                        help='serve every track of the CD, one reader at a time')
    parser.add_argument('--start-pcm', default=None,
                        help='start buffer of the track (raw PCM in RAM, /run); '
                             'taken over and removed')
    parser.add_argument('--verified-toc', default=None,
                        help='TOC the player read and checked right before PLAY (JSON); '
                        'without it the server reads the TOC from the drive itself')
    arguments = parser.parse_args()
    try:
        track_stream_path(arguments.track, session_id=arguments.session_id)
    except ValueError as exc:
        parser.error(str(exc))
    streaming_config = StreamingConfig.load(arguments.config)
    if arguments.max_buffer_mib is not None:
        if not MIN_BUFFER_MIB <= arguments.max_buffer_mib <= MAX_BUFFER_MIB:
            parser.error(f'max-buffer-mib must be {MIN_BUFFER_MIB}..{MAX_BUFFER_MIB}')
        streaming_config = StreamingConfig(max_buffer_mib=arguments.max_buffer_mib)
    if arguments.verified_toc is not None:
        # The player checked this TOC on the drive just before PLAY; reading
        # it again would only delay the start (cdparanoia -Q).
        toc = decode_toc_from_command_line(arguments.verified_toc)
        print(f'TOC from the player, checked before PLAY: {len(toc.tracks)} tracks', flush=True)
    else:
        toc = read_toc(arguments.device)
    track = toc.get_track(arguments.track)
    command = cdparanoia_command(arguments.device, arguments.track)
    # Reserve 58,800 PCM bytes WITHIN the configured budget, not on top of it.
    preloaded = take_start_buffer(arguments.start_pcm, track.pcm_bytes,
                                  streaming_config.capacity_bytes - CHUNK)
    stream = TrackStream(track.pcm_bytes, streaming_config.capacity_bytes, command,
                         arguments.write_timeout, arguments.initial_prebuffer_ms,
                         probe_cache=ProbeCache(CHUNK), preloaded=preloaded)
    if arguments.disc:
        server_cm = DiscServer((arguments.bind, arguments.port), stream, arguments.track,
                               tracks={toc_track.number: toc_track.pcm_bytes
                                       for toc_track in toc.tracks},
                               command_for=lambda track_number: cdparanoia_command(
                                   arguments.device, track_number),
                               cover=arguments.cover, session_id=arguments.session_id)
    else:
        server_cm = TrackServer((arguments.bind, arguments.port), stream, arguments.track,
                                cover=arguments.cover,
                                session_id=arguments.session_id)
    with server_cm as server:
        print(f'Serving http://{arguments.bind}:{arguments.port}{server.route} '
              f'PCM={track.pcm_bytes} RAM={streaming_config.capacity_bytes} '
              f'initial_prebuffer_ms={arguments.initial_prebuffer_ms}', flush=True)
        stream.start() # Start only AFTER server successfully binds.
        try: server.serve_forever(poll_interval=.2)
        except KeyboardInterrupt: pass

if __name__ == '__main__': main()
