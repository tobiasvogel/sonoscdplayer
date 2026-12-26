"""Smooth playback time on the display between two Sonos position reads.

The player reads the position from the speaker at most every 2 seconds and
adds when it read it (``progress.sampled_monotonic``, CLOCK_MONOTONIC of the
same device). While our own playback runs, the display counts on from that
reading once per second - at most ``MAX_COUNT_SECONDS`` beyond it and never
past the track length. Without a new reading the time stands still; paused,
foreign or unknown playback is shown exactly as read. A step back of one
second right after a new reading is not shown, so the time never twitches
backwards.
"""
from __future__ import annotations

import copy
import time

MAX_COUNT_SECONDS = 3
# Readings older than this (player stuck or clocks unrelated) are not counted on.
MAX_SAMPLE_AGE = 10.0


class ProgressClock:
    """Holds the last shown second; ``apply`` returns the state to render."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._shown = None   # (track, seconds)

    def apply(self, state, now=None):
        """The status with the elapsed time advanced to ``now`` while playing, so the
        display counts every second between status reads; unchanged otherwise.
        """
        if not isinstance(state, dict):
            self._shown = None
            return state
        progress = state.get('progress')
        player = state.get('player') if isinstance(state.get('player'), dict) else {}
        sonos = state.get('sonos') if isinstance(state.get('sonos'), dict) else {}
        if (not isinstance(progress, dict) or player.get('mode') != 'PLAYING'
                or sonos.get('owned') is not True):
            self._shown = None
            return state
        elapsed = progress.get('elapsed_seconds')
        duration = progress.get('duration_seconds')
        sampled = progress.get('sampled_monotonic')
        if type(elapsed) is not int or type(sampled) not in (int, float):
            self._shown = None
            return state
        now = self.clock() if now is None else now
        age = now - sampled
        shown = elapsed
        if 0 <= age <= MAX_SAMPLE_AGE:
            shown = elapsed + min(MAX_COUNT_SECONDS, int(age))
        if type(duration) is int:
            shown = min(shown, duration)
        track = player.get('track')
        if self._shown is not None and self._shown[0] == track and shown == self._shown[1] - 1:
            shown = self._shown[1]          # no twitch back by one second
        self._shown = (track, shown)
        if shown == elapsed:
            return state
        result = copy.copy(state)
        result['progress'] = {**progress, 'elapsed_seconds': shown}
        return result
