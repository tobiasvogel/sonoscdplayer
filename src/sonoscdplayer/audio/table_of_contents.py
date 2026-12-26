#!/usr/bin/env python3
"""The table of contents of an audio CD, read with ``cdparanoia -Q``.

Positions are in sectors (1/75 s, 2352 bytes of PCM). A track's end sector
is exclusive. Run as a program it prints the tracks of a drive.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import re
import subprocess

SECTOR_BYTES = 2352
SECTORS_PER_SECOND = 75
PCM_BYTES_PER_SECOND = 176400

ROW = re.compile(
    r"^\s*(?P<number>\d+)\.\s+"
    r"(?P<length>\d+)\s+\[[^\]]+\]\s+"
    r"(?P<start>\d+)\s+\[[^\]]+\]\s+"
    r"(?P<copy>yes|no)\s+(?P<pre>yes|no)\s+(?P<channels>\d+)\s*$",
    re.I,
)
TOTAL = re.compile(r"^\s*TOTAL\s+(?P<total>\d+)\s+\[[^\]]+\]", re.I)


class TOCError(ValueError):
    """Unusable or inconsistent CD-DA TOC."""


@dataclass(frozen=True)
class Track:
    """One audio track: number, sector range, channels and pre-emphasis."""
    number: int
    start_lsn: int
    end_lsn_exclusive: int
    channels: int
    preemphasis: bool

    @property
    def sectors(self) -> int:
        """Length in sectors."""
        return self.end_lsn_exclusive - self.start_lsn

    @property
    def pcm_bytes(self) -> int:
        """Length in bytes of PCM (without WAV header)."""
        return self.sectors * SECTOR_BYTES

    @property
    def duration_seconds(self) -> float:
        """Length in seconds."""
        return self.sectors / SECTORS_PER_SECOND


@dataclass(frozen=True)
class DiscTOC:
    """All audio tracks and the start of the lead-out (end of the disc)."""
    tracks: tuple[Track, ...]
    leadout_lsn: int

    def get_track(self, number: int) -> Track:
        """The track with this number; raises TOCError if there is none."""
        for track in self.tracks:
            if track.number == number:
                return track
        raise TOCError(f"Track {number} not found")


def encode_toc_for_command_line(toc: DiscTOC) -> str:
    """The TOC as compact JSON, to hand it to another process (see below)."""
    import json
    return json.dumps({
        'leadout_lsn': toc.leadout_lsn,
        'tracks': [[track.number, track.start_lsn, track.end_lsn_exclusive, track.channels,
                    track.preemphasis]
                   for track in toc.tracks],
    }, separators=(',', ':'))


def decode_toc_from_command_line(text: str) -> DiscTOC:
    """The TOC written by ``encode_toc_for_command_line``; same checks as a read TOC.

    Raises:
        TOCError: the text is not a complete, consistent TOC.
    """
    import json
    try:
        toc_json = json.loads(text)
        rows = toc_json['tracks']
        leadout_lsn = toc_json['leadout_lsn']
        tracks = tuple(Track(int(number), int(start), int(end), int(channels), bool(preemphasis))
                       for number, start, end, channels, preemphasis in rows)
    except (ValueError, TypeError, KeyError) as exc:
        raise TOCError(f'TOC handed over on the command line is invalid: {exc}') from exc
    if not tracks or type(leadout_lsn) is not int:
        raise TOCError('TOC handed over on the command line has no tracks')
    for index, track in enumerate(tracks):
        previous_end = tracks[index - 1].end_lsn_exclusive if index else track.start_lsn
        if (track.number != index + 1 or track.start_lsn < 0 or track.sectors <= 0
                or track.start_lsn != previous_end or track.channels not in (2, 4)):
            raise TOCError(f'TOC handed over on the command line is inconsistent at track {track.number}')
    return DiscTOC(tracks, leadout_lsn)


def parse_cdparanoia_query(output: str) -> DiscTOC:
    """Parse cdparanoia -Q text. Reject incomplete or inconsistent track maps."""
    parsed = []
    total_values = []
    for line in output.splitlines():
        match = ROW.match(line)
        if match:
            parsed.append((int(match['number']), int(match['start']),
                           int(match['length']), int(match['channels']),
                           match['pre'].lower() == 'yes'))
        match = TOTAL.match(line)
        if match:
            total_values.append(int(match['total']))

    if not parsed:
        raise TOCError('No CD-DA tracks found in cdparanoia TOC output')
    if len(total_values) != 1:
        raise TOCError('Exactly one TOTAL / lead-out entry required')
    # Track 1 usually starts at LSN 0, but some CDs start it a few sectors
    # (or a hidden track's length) later; only its number is fixed.
    if parsed[0][0] != 1 or parsed[0][1] < 0:
        raise TOCError('Expected first audio track number 1 at a valid LSN')
    tracks = []
    for i, (track_number, start, length, channels, preemphasis) in enumerate(parsed):
        if track_number != i + 1:
            raise TOCError(f'Nonconsecutive track number: {track_number}')
        if length <= 0:
            raise TOCError(f'Track {track_number} has invalid length {length}')
        if channels not in (2, 4):
            raise TOCError(f'Track {track_number} has unexpected channels={channels}')
        end = start + length
        if i and start != tracks[-1].end_lsn_exclusive:
            raise TOCError(f'Gap or overlap before track {track_number}')
        tracks.append(Track(track_number, start, end, channels, preemphasis))
    # cdparanoia's TOTAL is the sum of the track lengths: the lead-out LSN
    # when track 1 starts at 0, otherwise that much less than it.
    leadout = tracks[-1].end_lsn_exclusive
    total = total_values[0]
    if total not in (leadout, leadout - tracks[0].start_lsn):
        raise TOCError(f'Lead-out mismatch: last end={leadout}, TOTAL={total}')
    return DiscTOC(tuple(tracks), leadout)


def read_toc(device: str = '/dev/sr0', timeout: int = 30) -> DiscTOC:
    """Query the drive without ripping audio; no fallback to stale TOC."""
    try:
        result = subprocess.run(
            ['cdparanoia', '-d', device, '-Q'],
            text=True, capture_output=True, timeout=timeout, check=False,
        )
    except FileNotFoundError as exc:
        raise TOCError('cdparanoia is not installed') from exc
    except subprocess.TimeoutExpired as exc:
        raise TOCError(f'cdparanoia TOC query timed out after {timeout}s') from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-300:]
        raise TOCError(f'cdparanoia -Q failed (exit={result.returncode}): {detail}')
    return parse_cdparanoia_query(result.stdout + '\n' + result.stderr)


def main() -> int:
    """Command line: print the tracks of the drive given with --device."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', required=True, help='Current optical drive path (e.g. /dev/sr1)')
    args = parser.parse_args()
    try:
        toc = read_toc(args.device)
    except TOCError as exc:
        print(f'ERROR: {exc}')
        return 1
    print(f'DEVICE={args.device} TRACKS={len(toc.tracks)} LEADOUT_LSN={toc.leadout_lsn}')
    print('TRACK  START_LSN  END_EXCLUSIVE  SECTORS  DURATION_S  PCM_BYTES')
    for track in toc.tracks:
        print(f'{track.number:5d}  {track.start_lsn:9d}  {track.end_lsn_exclusive:13d}  '
              f'{track.sectors:7d}  {track.duration_seconds:10.3f}  {track.pcm_bytes:9d}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
