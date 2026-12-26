"""Standby in the display service: follow the player, wake on any key.

The player decides (``standby`` in its status). This class tells the display
service when to switch the panel off and on, reports key presses on the
encoder, CONNECT and POWER to the player (``wake``) and makes the first key
press after standby only wake the display, never act in the menu.
"""
from __future__ import annotations

import time

# The player learns of activity at most this often while keys are used.
NOTIFY_SECONDS = 20.0
# Further events of the turn or press that woke the display are swallowed.
WAKE_SWALLOW_SECONDS = 0.5
# A status requested before the wake reached the player is ignored.
WAKE_IGNORE_STANDBY_SECONDS = 2.0


def only_wakes(name, event):
    """Short presses and turns only wake; held gestures (POWER held to shut
    down, CONNECT held for the network) are deliberate and also act."""
    return name in ('encoder', 'encoder_sw') or (name, event) in (
        ('power', 'short'), ('connect', 'status'))


class DisplayStandby:
    """Panel state of the display service; ``notify`` sends ``wake`` to the player."""

    def __init__(self, notify, *, clock=time.monotonic):
        self.notify = notify
        self.clock = clock
        self.dark = False
        self._next_notify = 0.0
        self._woken_at = None

    def _send(self, now):
        self._next_notify = now + NOTIFY_SECONDS
        try:
            self.notify()
        except (OSError, ValueError, TimeoutError):
            pass  # the player is busy or restarting: the display wakes anyway

    def handle_button_event(self, name=None, event=None, now=None):
        """A key press or turn. True: it only woke the display, do not act on it."""
        now = self.clock() if now is None else now
        swallow = name is None or only_wakes(name, event)
        if self.dark:
            self.dark = False
            self._woken_at = now
            self._send(now)
            return swallow
        if (swallow and self._woken_at is not None
                and now - self._woken_at < WAKE_SWALLOW_SECONDS):
            return True
        if now >= self._next_notify:
            self._send(now)
        return False

    def follow(self, state, *, keep_on=False, now=None):
        """Whether the panel should be dark for this player status."""
        now = self.clock() if now is None else now
        dark = isinstance(state, dict) and state.get('standby') is True
        if keep_on:
            # A screen that must stay readable (setup, power menu, shutdown):
            # keep the player's timer from running out meanwhile.
            dark = False
            if now >= self._next_notify:
                self._send(now)
        if (dark and self._woken_at is not None
                and now - self._woken_at < WAKE_IGNORE_STANDBY_SECONDS):
            dark = False
        self.dark = dark
        return dark

    def request(self, now=None):
        """Standby chosen in the POWER menu: dark at once (the player confirms)."""
        self.dark = True
        self._woken_at = None
