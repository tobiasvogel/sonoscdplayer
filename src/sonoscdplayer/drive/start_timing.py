"""Measure how long the drive needs from standby to the first audio.

Basis for the start buffer (the beginning of a track read into RAM before
PLAY): run through ``tools/measure_drive_start.py`` with an audio CD in the
drive and the player stopped. Each cycle does what the player does:

1. spin the drive down (``sg_start --stop``) and leave it idle,
2. wake it (``sg_start --start``) and read the table of contents
   (``cdparanoia -Q``), as the player checks the CD before PLAY,
3. read the track continuously like the player (``cdparanoia -r <track> -``)
   and note when each piece of audio arrives.

From the arrival times follows how many seconds of audio a start buffer must
hold so that playback starting the moment PLAY is pressed never runs dry:
the largest lag between the time since PLAY and the audio read so far.
No audio is stored; the report contains no serials or CD titles.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import os
import subprocess
import time

from sonoscdplayer.audio.table_of_contents import (PCM_BYTES_PER_SECOND, TOCError, parse_cdparanoia_query)

CHUNK = 64 * 1024
SAMPLE_SECONDS = 0.25          # arrival times are kept at this resolution


@dataclass
class Cycle:
    """One measurement; all times in seconds since the wake command."""
    label: str                  # 'standby' or 'spinning'
    idle_seconds: float
    start_command: float | None = None
    table_of_contents: float | None = None
    first_audio: float | None = None
    audio_seconds: float = 0.0
    read_speed: float | None = None     # x playback speed after the first audio
    needed_buffer: float | None = None  # seconds of audio to bridge the start
    error: str | None = None
    arrivals: list = field(default_factory=list)  # (seconds, audio seconds)


@dataclass
class TimingReport:
    """All measured start cycles of one run of tools/measure_drive_start.py."""
    software_version: str
    drive: str
    track: int
    offset_seconds: int
    cycles: list = field(default_factory=list)

    def standby_cycles(self):
        """The cycles that started from a stopped drive and did not fail."""
        return [cycle for cycle in self.cycles if cycle.label == 'standby' and cycle.error is None]

    def summary(self):
        """Worst case of the standby cycles; None if none succeeded."""
        cycles = self.standby_cycles()
        if not cycles:
            return None
        worst = max(cycle.needed_buffer for cycle in cycles)
        speeds = [cycle.read_speed for cycle in cycles if cycle.read_speed]
        return {'cycles': len(cycles),
                'first_audio_max': max(cycle.first_audio for cycle in cycles),
                'first_audio_min': min(cycle.first_audio for cycle in cycles),
                'needed_buffer_max': worst,
                'read_speed_min': min(speeds) if speeds else None,
                'buffer_mib_per_10_seconds': 10 * PCM_BYTES_PER_SECOND / 2**20}

    def as_dict(self):
        """The report as plain data for ``--json``, timings rounded to 10 ms."""
        result = {'software_version': self.software_version, 'drive': self.drive,
                  'track': self.track, 'offset_seconds': self.offset_seconds,
                  'summary': self.summary(), 'cycles': []}
        for cycle in self.cycles:
            cycle_record = asdict(cycle)
            cycle_record['arrivals'] = [[round(arrival_seconds, 2), round(audio_seconds, 2)]
                                        for arrival_seconds, audio_seconds in cycle.arrivals]
            result['cycles'].append(cycle_record)
        return result


def needed_buffer(arrivals):
    """Seconds of audio that bridge the start if playback begins at time 0.

    ``arrivals`` are (seconds since PLAY, audio seconds read so far). Playback
    without a buffer would run dry wherever the time exceeds the audio read;
    the largest such lag is what a start buffer has to hold. With a buffer of
    B seconds the reader continues at B instead of 0; the lag is the same.
    After the last arrival nothing more is known, so read long enough.
    """
    if not arrivals:
        return 0.0
    # Before the first piece nothing was there at all.
    return max(arrivals[0][0], *(seconds - audio for seconds, audio in arrivals))


def read_speed(arrivals):
    """Audio seconds per second between the first and the last arrival."""
    if len(arrivals) < 2:
        return None
    first_arrival_seconds, first_audio_seconds = arrivals[0]
    last_arrival_seconds, last_audio_seconds = arrivals[-1]
    if last_arrival_seconds <= first_arrival_seconds:
        return None
    return ((last_audio_seconds - first_audio_seconds)
            / (last_arrival_seconds - first_arrival_seconds))


def span(track, offset_seconds):
    """cdparanoia span from ``offset_seconds`` into the track to its end."""
    minutes, seconds = divmod(offset_seconds, 60)
    return f'{track}[{minutes}:{seconds:02d}.00]-{track}' if offset_seconds else str(track)


class StartTimer:
    """Runs the cycles; ``run``, ``popen``, ``clock``, ``sleep`` and ``read`` are injectable."""

    def __init__(self, device, *, run=subprocess.run, popen=subprocess.Popen,
                 clock=time.monotonic, sleep=time.sleep, read=os.read):
        self.device = device
        self.run = run
        self.popen = popen
        self.clock = clock
        self.sleep = sleep
        self.read = read

    def _command(self, command, timeout):
        result = self.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        if result.returncode != 0:
            raise RuntimeError(f'{command[0]} {command[1]} exited with code {result.returncode}')
        return result

    def table_of_contents(self):
        """Read the disc's table of contents with ``cdparanoia -Q``.

        Raises:
            RuntimeError: cdparanoia failed.
        """
        result = self._command(['cdparanoia', '-d', self.device, '-Q'], 60)
        return parse_cdparanoia_query(result.stdout + '\n' + result.stderr)

    def read_audio(self, track, offset_seconds, audio_seconds, started, *, timeout=90.0):
        """Stream the track like the player; return (seconds, audio seconds) samples."""
        wanted = int(audio_seconds * PCM_BYTES_PER_SECOND)
        process = self.popen(['cdparanoia', '-q', '-d', self.device, '-r',
                              span(track, offset_seconds), '-'],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        arrivals, total, last_kept = [], 0, None
        try:
            descriptor = process.stdout.fileno()
            while total < wanted:
                if self.clock() - started > timeout:
                    raise TimeoutError(f'no complete audio after {timeout:.0f} s')
                piece = self.read(descriptor, CHUNK)
                if not piece:
                    break
                total += len(piece)
                now = self.clock() - started
                if last_kept is None or now - last_kept >= SAMPLE_SECONDS or total >= wanted:
                    arrivals.append((now, total / PCM_BYTES_PER_SECOND))
                    last_kept = now
        finally:
            process.kill()
            process.wait()
        if not arrivals:
            raise RuntimeError('cdparanoia delivered no audio')
        return arrivals

    def cycle(self, track, *, idle_seconds, audio_seconds, offset_seconds=0,
              spin_down=True, progress=lambda text: None):
        """Measure one start: optionally stop the drive and wait, then START, read the
        table of contents and read ``audio_seconds`` of the track.

        Returns:
            The ``Cycle``; a failed step is recorded in its ``error``, not raised.
        """
        cycle = Cycle('standby' if spin_down else 'spinning', float(idle_seconds))
        try:
            if spin_down:
                self._command(['sg_start', '--stop', self.device], 15)
                waited = 0
                while waited < idle_seconds:
                    step = min(10, idle_seconds - waited)
                    progress(f'drive in standby, wake in {idle_seconds - waited:.0f} s')
                    self.sleep(step)
                    waited += step
            started = self.clock()
            self._command(['sg_start', '--start', self.device], 60)
            cycle.start_command = self.clock() - started
            self.table_of_contents()
            cycle.table_of_contents = self.clock() - started
            arrivals = self.read_audio(track, offset_seconds, audio_seconds, started)
        except FileNotFoundError:
            raise                       # a missing tool ends the measurement
        except (OSError, RuntimeError, TimeoutError, TOCError, subprocess.TimeoutExpired) as exc:
            cycle.error = f'{type(exc).__name__}: {exc}'
            return cycle
        cycle.arrivals = arrivals
        cycle.first_audio = arrivals[0][0]
        cycle.audio_seconds = arrivals[-1][1]
        cycle.read_speed = read_speed(arrivals)
        cycle.needed_buffer = needed_buffer(arrivals)
        return cycle


def choose_track(toc, wanted):
    """'first', 'last' or a track number present on the disc."""
    numbers = [track.number for track in toc.tracks]
    if wanted == 'first':
        return numbers[0]
    if wanted == 'last':
        return numbers[-1]
    number = int(wanted)
    if number not in numbers:
        raise ValueError(f'track {number} is not on this CD (1..{numbers[-1]})')
    return number


def format_report(report):
    """The report as a readable table with a summary of the standby cycles."""
    lines = [f'SonosCDPlayer drive start timing {report.software_version}', '',
             f'Drive:  {report.drive}',
             f'Track:  {report.track}' + (f', from {report.offset_seconds} s' if report.offset_seconds else ''),
             '', '  cycle     idle   wake   TOC    first audio  speed   start buffer needed']
    for number, cycle in enumerate(report.cycles, 1):
        if cycle.error:
            lines.append(f'  {number} {cycle.label:<8} {cycle.idle_seconds:4.0f}s  failed: {cycle.error}')
            continue
        lines.append(f'  {number} {cycle.label:<8} {cycle.idle_seconds:4.0f}s {cycle.start_command:5.1f}s '
                     f'{cycle.table_of_contents:5.1f}s  {cycle.first_audio:6.1f} s    '
                     f'{cycle.read_speed or 0:4.1f}x   {cycle.needed_buffer:5.1f} s '
                     f'(measured {cycle.audio_seconds:.0f} s of audio)')
    summary = report.summary()
    lines.append('')
    if summary is None:
        lines.append('No standby cycle succeeded.')
    else:
        lines += [f'From standby: first audio after {summary["first_audio_min"]:.1f} to '
                  f'{summary["first_audio_max"]:.1f} s; a start buffer needs at least '
                  f'{summary["needed_buffer_max"]:.1f} s of audio '
                  f'({math.ceil(summary["needed_buffer_max"]) * PCM_BYTES_PER_SECOND / 2**20:.1f} MiB '
                  f'for {math.ceil(summary["needed_buffer_max"])} s).',
                  'Sonos itself adds its own start delay; that is not included here.']
    return '\n'.join(lines)
