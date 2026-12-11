#!/usr/bin/env python3
"""Measure how long the CD drive needs from standby to the first audio.

Insert an audio CD, stop the player and run from the installation:

    sudo systemctl stop sonoscdplayer-player.service
    .venv/bin/python tools/measure_drive_start.py
    sudo systemctl start sonoscdplayer-player.service

Each cycle spins the drive down, leaves it idle, wakes it like the player
before PLAY and reads the track continuously. One more cycle with a spinning
drive follows for comparison. The default takes about five minutes. The
report names the drive model only; please paste it into the chat or an issue.
See src/sonoscdplayer/drive/start_timing.py for what is measured.

Exit code: 0 measured, 1 every standby cycle failed, 3 could not run.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from check_drive import (COULD_NOT_RUN, PLAYER_SERVICE, choose_device,  # noqa: E402
                         player_service_running)
from sonoscdplayer.drive.disc_startup import optical_devices  # noqa: E402
from sonoscdplayer.drive.drive_check import describe_drive  # noqa: E402
from sonoscdplayer.drive.drive_lock import drive_lock  # noqa: E402
from sonoscdplayer.drive.start_timing import (StartTimer, TimingReport, choose_track,  # noqa: E402
                                              format_report)
from sonoscdplayer.system import version  # noqa: E402


def bounded(low, high, kind=int):
    def parse(text):
        value = kind(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f'must be {low}..{high}')
        return value
    return parse


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(
        description='Measure the time from drive standby to the first audio (player stopped).')
    parser.add_argument('--device', default='auto', help='e.g. /dev/sr0 (default: first CD drive)')
    parser.add_argument('--cycles', type=bounded(1, 10), default=3,
                        help='standby cycles (default 3)')
    parser.add_argument('--idle', type=bounded(5, 1800), default=60,
                        help='seconds in standby before each wake (default 60)')
    parser.add_argument('--audio', type=bounded(10, 120), default=40,
                        help='seconds of audio to read per cycle (default 40)')
    parser.add_argument('--track', default='first',
                        help='first, last or a track number (default first: slowest part)')
    parser.add_argument('--offset', type=bounded(0, 600), default=0,
                        help='start reading this many seconds into the track (default 0)')
    parser.add_argument('--json', action='store_true', help='print the report as JSON')
    return parser.parse_args(argv)


def main(argv=None, *, run_command=subprocess.run, find_devices=optical_devices,
         timer_factory=StartTimer, lock=drive_lock) -> int:
    arguments = parse_arguments(argv)
    device = choose_device(arguments.device, find_devices=find_devices)
    if device is None:
        print('No CD drive found. Is it connected and shown as /dev/sr0?', file=sys.stderr)
        return COULD_NOT_RUN
    if player_service_running(run_command):
        print(f'The player is running and uses the drive. Stop it first:\n'
              f'  sudo systemctl stop {PLAYER_SERVICE}\n'
              f'and start it again afterwards:\n'
              f'  sudo systemctl start {PLAYER_SERVICE}', file=sys.stderr)
        return COULD_NOT_RUN
    def progress(text):
        if not arguments.json:
            print(f'... {text}', file=sys.stderr, flush=True)
    try:
        with lock(device, blocking=False) as acquired:
            if not acquired:
                print(f'{device} is in use by another SonosCDPlayer process.', file=sys.stderr)
                return COULD_NOT_RUN
            timer = timer_factory(device, run=run_command)
            try:
                track = choose_track(timer.table_of_contents(), arguments.track)
            except FileNotFoundError:
                print('cdparanoia is not installed (package cdparanoia).', file=sys.stderr)
                return COULD_NOT_RUN
            except Exception as exc:  # noqa: BLE001 - reported, nothing to clean up
                print(f'No readable audio CD: {exc}', file=sys.stderr)
                return COULD_NOT_RUN
            drive = describe_drive(device)
            name = ' '.join(part for part in (drive.vendor, drive.model) if part) or 'unknown drive'
            report = TimingReport(version.release(), name, track, arguments.offset)
            for number in range(1, arguments.cycles + 1):
                progress(f'cycle {number} of {arguments.cycles}')
                report.cycles.append(timer.cycle(
                    track, idle_seconds=arguments.idle, audio_seconds=arguments.audio,
                    offset_seconds=arguments.offset, progress=progress))
            progress('comparison with a spinning drive')
            report.cycles.append(timer.cycle(
                track, idle_seconds=0, audio_seconds=arguments.audio,
                offset_seconds=arguments.offset, spin_down=False))
    except FileNotFoundError:
        print('sg_start is not installed (package sg3-utils).', file=sys.stderr)
        return COULD_NOT_RUN
    except (ValueError, PermissionError) as exc:
        print(f'Cannot use {device}: {exc}', file=sys.stderr)
        return COULD_NOT_RUN
    print(json.dumps(report.as_dict(), indent=1) if arguments.json else '\n' + format_report(report))
    return 0 if report.summary() is not None else 1


if __name__ == '__main__':
    raise SystemExit(main())
