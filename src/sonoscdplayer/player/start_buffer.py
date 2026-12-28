"""Start buffer: read the beginning of the selected track into RAM while idle.

With a start buffer Sonos can start the moment PLAY is pressed; the CD reader
continues where the buffer ends (see track_http_server --start-pcm). Without
one, or with one that does not match, PLAY works exactly as before.

Rules (playing always comes first):

* Filled only while the player is stopped with a READY disc whose table of
  contents is known, the drive is awake and no other reader runs - after a
  CD was read, after STOP or the end of the CD, and after a track was chosen.
  It starts ``QUIET_SECONDS`` after the last control action, so choosing a
  track never waits for the drive.
* Filling runs in its own thread with its own cdparanoia process, never on
  the player's worker. Every control action that needs the drive or changes
  the track interrupts it at once (process killed, lock released); a
  partial buffer is thrown away.
* Only a complete buffer for the same drive, disc (table of contents) and
  track is handed over. The audio stays in RAM: /run is a tmpfs.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import threading
import time

from sonoscdplayer.audio.table_of_contents import SECTOR_BYTES, SECTORS_PER_SECOND
from sonoscdplayer.drive.drive_lock import drive_lock

QUIET_SECONDS = 2.5          # after the last control action
RETRY_SECONDS = 30.0         # after a failed fill of the same track
FILE_NAME = 'start-buffer.pcm'
TEMP_NAME = 'start-buffer.tmp'


@dataclass(frozen=True)
class BufferKey:
    """What a buffer belongs to: drive, disc and track."""
    device: str
    toc: object               # DiscTOC (frozen, comparable)
    track: int


def span(track, sectors):
    """cdparanoia span for the first ``sectors`` sectors of ``track``."""
    last = sectors - 1
    minutes, rest = divmod(last, SECTORS_PER_SECOND * 60)
    seconds, frames = divmod(rest, SECTORS_PER_SECOND)
    return f'{track}[0:00.00]-{track}[{minutes}:{seconds:02d}.{frames:02d}]'


def max_seconds(max_buffer_mib, *, reserve_bytes=58800):
    """Longest start buffer that fits the stream server's RAM ring."""
    return max(0, (max_buffer_mib * 2**20 - reserve_bytes) // (SECTORS_PER_SECOND * SECTOR_BYTES))


class StartBuffer:
    """One start buffer in ``directory``; all methods are thread-safe and quick."""

    def __init__(self, directory, seconds, *, popen=subprocess.Popen, clock=time.monotonic,
                 lock=drive_lock, log=lambda text: print(text, flush=True)):
        if type(seconds) is not int or seconds < 1:
            raise ValueError('start buffer seconds must be a positive integer')
        self.directory = Path(directory)
        self.seconds = seconds
        self.popen = popen
        self.clock = clock
        self.lock = lock
        self.log = log
        self.path = self.directory / FILE_NAME
        self._temp = self.directory / TEMP_NAME
        self._guard = threading.Lock()
        self._ready = None            # BufferKey of the complete file
        self._fill = None             # (key, thread, cancel event, process holder)
        self._quiet_until = clock() + QUIET_SECONDS
        self._failed = {}             # BufferKey -> time of the failure
        self._remove_files()

    # ---- called from the socket loop (control actions) -------------------

    def interrupt(self, *, wait=1.0):
        """A control action: stop filling at once and wait before the next fill."""
        with self._guard:
            self._quiet_until = self.clock() + QUIET_SECONDS
        self._stop_fill(wait)

    # ---- called from the player's worker ----------------------------------

    def active(self):
        """True while a fill reads the CD (counts as drive activity)."""
        with self._guard:
            return self._fill is not None and self._fill[1].is_alive()

    def update(self, wanted):
        """Fill for ``wanted`` (BufferKey, sectors) when idle; None: not idle."""
        if wanted is None:
            self._stop_fill(1.0)
            return
        buffer_key, sectors = wanted
        with self._guard:
            if self._ready is not None and self._ready.toc != buffer_key.toc:
                self._ready = None              # another CD: free the RAM now
                self._remove(self.path)
            filling = self._fill[0] if self._fill is not None and self._fill[1].is_alive() else None
            if filling == buffer_key or self._ready == buffer_key:
                return
        if filling is not None:
            self._stop_fill(1.0)                # selection changed without an action
            return
        with self._guard:
            now = self.clock()
            failed = self._failed.get(buffer_key)
            if now < self._quiet_until or (failed is not None and now - failed < RETRY_SECONDS):
                return
            cancel = threading.Event()
            holder = {}
            thread = threading.Thread(target=self._run, args=(buffer_key, sectors, cancel, holder),
                                      daemon=True, name='start-buffer')
            # The socket loop may interrupt as soon as _guard is released.
            thread.start()
            self._fill = (buffer_key, thread, cancel, holder)

    def take(self, buffer_key):
        """At PLAY: the complete buffer for ``key`` (the server removes it), or None."""
        self._stop_fill(1.0)
        with self._guard:
            matches = self._ready == buffer_key and self.path.is_file()
            self._ready = None
        if not matches:
            self._remove(self.path)             # another track plays: free the RAM
            return None
        return self.path

    def discard(self):
        """CD ejected or changed: drop everything."""
        self._stop_fill(1.0)
        with self._guard:
            self._ready = None
        self._remove_files()

    # ---- internals ---------------------------------------------------------

    def _stop_fill(self, wait):
        with self._guard:
            fill, self._fill = self._fill, None
            if fill is None:
                return
            _, thread, cancel, holder = fill
            cancel.set()
        process = holder.get('process')
        if process is not None and process.poll() is None:
            process.kill()
        thread.join(wait)

    def _run(self, buffer_key, sectors, cancel, holder):
        started = self.clock()
        is_buffer_ready = is_drive_busy = False
        try:
            with self.lock(buffer_key.device, blocking=False) as acquired:
                if not acquired or cancel.is_set():
                    is_drive_busy = True                 # the drive is in use: try again shortly
                    return
                with open(self._temp, 'wb') as output_file:
                    process = self.popen(['cdparanoia', '-q', '-d', buffer_key.device, '-r',
                                          span(buffer_key.track, sectors), '-'],
                                         stdout=output_file, stderr=subprocess.DEVNULL)
                    holder['process'] = process
                    if cancel.is_set():
                        process.kill()
                    code = process.wait()
            if cancel.is_set():
                return
            size = self._temp.stat().st_size
            if code != 0 or size != sectors * SECTOR_BYTES:
                self.log(f'[start-buffer] track={buffer_key.track} not filled '
                         f'(exit {code}, {size} of {sectors * SECTOR_BYTES} bytes)')
                return
            with self._guard:
                if not cancel.is_set():
                    # Publish the bytes and their key together, or keep both.
                    os.replace(self._temp, self.path)
                    self._ready = buffer_key
                    is_buffer_ready = True
            if is_buffer_ready:
                self.log(f'[start-buffer] track={buffer_key.track} ready: '
                         f'{sectors / SECTORS_PER_SECOND:.0f} s in {self.clock() - started:.1f} s')
        except Exception as exc:  # never let the buffer disturb the player
            self.log(f'[start-buffer] track={buffer_key.track} failed: {type(exc).__name__}: {exc}')
        finally:
            if not is_buffer_ready:
                self._remove(self._temp)
                with self._guard:
                    if is_drive_busy:
                        self._quiet_until = self.clock() + QUIET_SECONDS
                    elif not cancel.is_set():
                        self._failed[buffer_key] = self.clock()

    @staticmethod
    def _remove(path):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def _remove_files(self):
        self._remove(self._temp)
        self._remove(self.path)


def wanted_buffer(controller, power, disc_monitor, seconds):
    """(BufferKey, sectors) to fill now, or None if the player is not idle."""
    from sonoscdplayer.drive.disc_monitor import cdtext_busy, locally_idle_for_disc_io
    from sonoscdplayer.player.state import Mode
    status = controller.disc_status
    toc = controller.display_toc
    track = controller.state.selected_track
    if (controller.state.mode != Mode.STOPPED or toc is None or track is None
            or status is None or status.mode.value != 'READY'
            or not locally_idle_for_disc_io(controller)
            or (disc_monitor is not None and cdtext_busy(disc_monitor))):
        return None
    policy = getattr(power, 'idle_policy', None) if power is not None else None
    if policy is not None and (policy.spun_down or policy.wake_in_progress
                               or policy.wake_fault_latched or policy.stop_attempted):
        return None                             # never wake the drive for this
    try:
        length = toc.get_track(track).sectors
    except ValueError:
        return None
    device = getattr(controller.server, 'device', None)
    if not device:
        return None
    return BufferKey(device, toc, track), min(seconds * SECTORS_PER_SECOND, length)
