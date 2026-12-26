"""Standby: display off and LEDs at minimum while nothing happens.

The player owns the decision and reports it as ``standby`` in the status
reply; the display and LED services only follow it. No hardware here.

- Automatic: after ``idle_minutes`` without a key press and without
  playback. Starting or running playback keeps the player awake; PAUSED,
  STOPPED, NO_DISC and ERROR count as idle.
- Manual: the ``standby`` command (POWER menu), also during playback.
- Wake: a key press (playback commands, or ``wake`` from the display service
  for encoder, CONNECT and POWER), and every change of the player mode or the
  disc state (CD inserted or removed, playback started elsewhere, an error).
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

ACTIVE_MODES = frozenset(('STARTING', 'PLAYING'))
# Commands that stand for a key press (buttons, volume, the drive) or a
# deliberate action elsewhere. Read-only polls never wake the player.
_WAKE_COMMANDS = frozenset((
    'play', 'playpause', 'pause', 'resume', 'next', 'previous', 'eject', 'stop',
    'reset', 'play-selected', 'drive-activity', 'wake'))
_WAKE_PATTERN = re.compile(r'(select [0-9]{1,3}|volume [+-][0-9]{1,2})')


@dataclass(frozen=True)
class StandbyConfig:
    """``[standby]`` in player.toml."""
    enabled: bool = True
    idle_minutes: int = 5

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError('standby.enabled must be true or false')
        if type(self.idle_minutes) is not int or not 1 <= self.idle_minutes <= 240:
            raise ValueError('standby.idle_minutes must be an integer 1..240')

    @classmethod
    def from_settings(cls, settings):
        """Read ``[standby]`` from the parsed player.toml (defaults if absent).

        Raises:
            ValueError: not a table, unknown keys or invalid values.
        """
        section = settings.get('standby', {})
        if not isinstance(section, dict):
            raise ValueError('standby must be a TOML table')
        unknown = set(section) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError('unknown standby keys: ' + ','.join(sorted(unknown)))
        return cls(**section)


def wakes(request):
    """True if this control request stands for a key press or an action."""
    if not isinstance(request, dict) or not isinstance(request.get('command'), str):
        return False
    command = request['command'].strip().lower()
    return command in _WAKE_COMMANDS or _WAKE_PATTERN.fullmatch(command) is not None


def _signature(state):
    player = state.get('player') if isinstance(state, dict) else None
    disc = state.get('disc') if isinstance(state, dict) else None
    return ((player or {}).get('mode') if isinstance(player, dict) else None,
            (disc or {}).get('mode') if isinstance(disc, dict) else None)


class Standby:
    """Idle timer of the player; called from the socket loop only."""

    def __init__(self, config=StandbyConfig(), *, clock=time.monotonic):
        self.config = config
        self.clock = clock
        self._last_activity = clock()
        self._manual = False
        self._signature = None
        self.active = False

    def activity(self, now=None):
        """A key press or an action: wake up and restart the timer."""
        self._last_activity = self.clock() if now is None else now
        self._manual = False
        self.active = False

    def request(self):
        """Standby now (POWER menu), also during playback."""
        if self.config.enabled:
            self._manual = True
            self.active = True

    def evaluate(self, state, now=None):
        """Whether the player is in standby with this status; updates the timer."""
        now = self.clock() if now is None else now
        signature = _signature(state)
        if self._signature is not None and signature != self._signature:
            self.activity(now)
        self._signature = signature
        if not self.config.enabled:
            self.active = False
        elif self._manual:
            self.active = True
        else:
            self.active = (signature[0] not in ACTIVE_MODES and
                           now - self._last_activity >= self.config.idle_minutes * 60)
        if signature[0] in ACTIVE_MODES and not self._manual:
            self._last_activity = now  # the timer starts when playback ends
        return self.active

    def annotate(self, reply, now=None):
        """Add ``standby`` to the state of a status reply (in place)."""
        state = reply.get('state') if isinstance(reply, dict) else None
        if isinstance(state, dict):
            state['standby'] = self.evaluate(state, now)
        return reply
