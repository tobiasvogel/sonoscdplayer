"""Pure visual display confirmation; no GPIO, I/O or persistent state writes.

The coordinator supplies the existing trial's absolute CLOCK_BOOTTIME deadline.
A trusted local adapter samples the debounced switch level and fresh encoder
detents, and acknowledges a frame only after it has actually been displayed.
This is a functional check, not authentication or proof of physical rewiring.
"""
from __future__ import annotations

from dataclasses import dataclass
from random import SystemRandom

COLORS = ('red', 'green', 'blue', 'yellow')
GRAY_LEVELS = (51, 119, 187, 255)
MAX_PRESS_NS = 800_000_000


@dataclass(frozen=True)
class Challenge:
    """Semantic prompt and options; positions are zero-based."""

    prompt: str
    options: tuple[str | int, ...]
    swatch: str | None = None

    def correct(self, index):
        if self.prompt == 'identify_color':
            return self.options[index] == self.swatch
        if self.prompt == 'brightest':
            return self.options[index] == max(self.options)
        return self.options[index] == min(self.options)


@dataclass(frozen=True)
class ConfirmationView:
    """Immutable renderer input; no controller-specific drawing commands."""

    status: str
    revision: int
    step: int
    challenge: Challenge | None
    selection: int | None


def _challenges(color, rng):
    targets = ['red', 'blue'] if color else ['brightest', 'darkest']
    rng.shuffle(targets)
    result = []
    for target in targets:
        options = list(COLORS if color else GRAY_LEVELS)
        rng.shuffle(options)
        result.append(Challenge('identify_color' if color else target,
                                tuple(options), target if color else None))
    return tuple(result)


def _time(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError('invalid boot-relative time')
    return value


class DisplayConfirmation:
    """Two local visual tasks with one immutable deadline and terminal outcome.

    All calls must be serialized by the adapter. Use backend_for(...).color
    for the capability, not the display controller name. A restart must not
    create another attempt; the future coordinator must handle that case.
    No method here commits a transition or executes a shutdown.
    """

    def __init__(self, *, color: bool, now_ns: int, deadline_ns: int, rng=None):
        if type(color) is not bool:
            raise ValueError('color capability must be boolean')
        self._last_ns = _time(now_ns)
        self._deadline_ns = _time(deadline_ns)
        if not self._deadline_ns:
            raise ValueError('invalid confirmation deadline')
        self._tasks = _challenges(color, rng if rng is not None else SystemRandom())
        self._step = 0
        self._revision = 0
        self._selection = None
        self._status = 'pending'
        self._presented = False
        self._released = False
        self._press_ns = None
        self.tick(now_ns)

    @property
    def deadline_ns(self):
        return self._deadline_ns

    @property
    def view(self):
        pending = self._status == 'pending'
        return ConfirmationView(self._status, self._revision, self._step + 1,
                                self._tasks[self._step] if pending else None,
                                self._selection if pending else None)

    def _new_frame(self):
        self._revision += 1
        self._presented = False
        self._released = False
        self._press_ns = None

    def _finish(self, status):
        self._status = status
        self._new_frame()

    def tick(self, now_ns):
        """Expire even without input; an independent monitor is still required."""
        now_ns = _time(now_ns)
        if now_ns < self._last_ns:
            return self.view
        self._last_ns = now_ns
        if self._status == 'pending' and now_ns >= self._deadline_ns:
            self._finish('timed_out')
        return self.view

    def presented(self, revision, *, now_ns):
        """Acknowledge the current frame after successful hardware rendering."""
        fresh = _time(now_ns) >= self._last_ns
        self.tick(now_ns)
        if (fresh and self._status == 'pending' and type(revision) is int
                and revision == self._revision and not self._presented):
            self._presented = True
            self._released = False
            self._press_ns = None
        return self.view

    def invalidate_input(self):
        """Discard a partly observed press after an input sampling gap."""
        self._released = False
        self._press_ns = None

    def sample(self, *, pressed: bool, turn: int = 0, now_ns: int):
        """Consume a fresh local sample, never a queued semantic UI command.

        turn is one completed detent (-1, 0, +1). A release-only sample after
        every new frame arms input. A short press followed by release confirms
        only a visible selection. Rotation while pressed invalidates the press.
        The adapter must discard old events and read the actual switch level;
        timestamps alone cannot establish that an event came from hardware.
        """
        if type(pressed) is not bool or type(turn) is not int or turn not in (-1, 0, 1):
            raise ValueError('invalid local encoder sample')
        fresh = _time(now_ns) > self._last_ns
        self.tick(now_ns)
        if not fresh or self._status != 'pending' or not self._presented:
            return self.view
        if not self._released:
            if not pressed and not turn:
                self._released = True
            return self.view
        if pressed:
            if turn:
                self._released = False
                self._press_ns = None
            elif self._press_ns is None and self._selection is not None:
                self._press_ns = now_ns
            return self.view
        if self._press_ns is not None:
            elapsed = now_ns - self._press_ns
            self._press_ns = None
            if not turn and 0 < elapsed < MAX_PRESS_NS:
                if not self._tasks[self._step].correct(self._selection):
                    self._finish('failed')
                elif self._step == 1:
                    self._finish('passed')
                else:
                    self._step += 1
                    self._selection = None
                    self._new_frame()
            return self.view
        if turn:
            self._selection = (0 if turn == 1 else 3) if self._selection is None else (
                self._selection + turn) % 4
            self._new_frame()
        return self.view
