"""Offline tests of the local display confirmation protocol."""
from random import Random

import pytest

from sonoscdplayer.ui.display_confirmation import (
    COLORS, GRAY_LEVELS, MAX_PRESS_NS, DisplayConfirmation,
)


class Harness:
    def __init__(self, color=False, seed=5, deadline=120_000_000_000):
        self.now = 0
        self.test = DisplayConfirmation(color=color, now_ns=self.now,
                                        deadline_ns=deadline, rng=Random(seed))

    @property
    def view(self):
        return self.test.view

    def sample(self, pressed=False, turn=0, elapsed=10_000_000):
        self.now += elapsed
        return self.test.sample(pressed=pressed, turn=turn, now_ns=self.now)

    def draw(self):
        self.test.presented(self.view.revision, now_ns=self.now)
        self.sample()  # fresh physical release after rendering

    def choose(self, index):
        self.draw()
        while self.view.selection != index:
            self.sample(turn=1)
            self.draw()

    def click(self):
        self.sample(pressed=True)
        return self.sample()

    def answer(self, correct=True):
        challenge = self.view.challenge
        index = next(i for i in range(4) if challenge.correct(i) == correct)
        self.choose(index)
        return self.click()


@pytest.mark.parametrize('color', [False, True])
@pytest.mark.parametrize('seed', range(8))
def test_two_tasks_and_terminal_success(color, seed):
    h = Harness(color, seed)
    tasks = []
    for step in (1, 2):
        assert h.view.step == step
        assert h.view.selection is None
        challenge = h.view.challenge
        tasks.append(challenge.swatch if color else challenge.prompt)
        assert set(challenge.options) == set(COLORS if color else GRAY_LEVELS)
        assert sum(challenge.correct(i) for i in range(4)) == 1
        h.answer()
        assert h.view.status == ('pending' if step == 1 else 'passed')
    assert set(tasks) == ({'red', 'blue'} if color else {'brightest', 'darkest'})
    assert h.view.challenge is None
    assert h.view.selection is None
    assert h.test.tick(h.test.deadline_ns).status == 'passed'


@pytest.mark.parametrize('color', [False, True])
def test_layout_and_task_order_vary(color):
    layouts, targets = set(), set()
    for seed in range(32):
        view = Harness(color, seed).view
        layouts.add(view.challenge.options)
        targets.add(view.challenge.swatch if color else view.challenge.prompt)
    assert len(layouts) > 4
    assert len(targets) == 2


@pytest.mark.parametrize('second', [False, True])
def test_wrong_answer_is_terminal(second):
    h = Harness()
    if second:
        h.answer()
    h.answer(correct=False)
    assert h.view.status == 'failed'
    h.draw()
    h.sample(turn=1)
    h.click()
    assert h.view.status == 'failed'


def test_no_default_and_blind_clicks_do_not_confirm():
    h = Harness()
    h.draw()
    for _ in range(6):
        h.click()
    assert h.view.selection is None
    assert h.view.step == 1 and h.view.status == 'pending'


def test_navigation_wraps_both_directions():
    h = Harness()
    h.draw()
    assert h.sample(turn=-1).selection == 3
    h.draw()
    assert h.sample(turn=1).selection == 0
    h.draw()
    assert h.sample(turn=-1).selection == 3


def test_unrendered_selection_cannot_be_confirmed():
    h = Harness()
    h.draw()
    h.sample(turn=1)
    h.click()
    assert h.view.status == 'pending' and h.view.step == 1
    assert h.view.selection == 0


def test_held_switch_after_render_requires_new_press():
    h = Harness()
    correct = next(i for i in range(4) if h.view.challenge.correct(i))
    h.choose(correct)
    # Simulate a fresh frame acknowledgment while the switch is held.
    h.sample(turn=1)
    h.test.presented(h.view.revision, now_ns=h.now)
    h.sample(pressed=True)
    h.sample(pressed=True)
    h.sample()
    assert h.view.step == 1 and h.view.status == 'pending'
    h.choose(correct)
    assert h.click().step == 2


def test_stale_frame_ack_and_stale_samples_ignored():
    h = Harness()
    h.draw()
    old = h.view.revision
    h.sample(turn=1)
    h.test.presented(old, now_ns=h.now)
    h.click()
    assert h.view.step == 1 and h.view.status == 'pending'
    h.draw()
    before = h.view
    h.test.sample(pressed=False, turn=1, now_ns=h.now - 1)
    h.test.sample(pressed=False, turn=1, now_ns=h.now)
    assert h.view == before


def test_duplicate_frame_ack_does_not_reset_inflight_press():
    h = Harness()
    h.choose(next(i for i in range(4) if h.view.challenge.correct(i)))
    h.sample(pressed=True)
    h.test.presented(h.view.revision, now_ns=h.now)
    assert h.sample().step == 2


def test_long_press_cannot_confirm():
    h = Harness()
    h.choose(next(i for i in range(4) if h.view.challenge.correct(i)))
    h.sample(pressed=True)
    h.sample(pressed=True, elapsed=MAX_PRESS_NS)
    h.sample()
    assert h.view.step == 1 and h.view.status == 'pending'
    assert h.click().step == 2


def test_rotation_during_press_invalidates_it():
    h = Harness()
    h.choose(next(i for i in range(4) if h.view.challenge.correct(i)))
    h.sample(pressed=True)
    h.sample(pressed=True, turn=1)
    h.sample(pressed=True)
    h.sample()
    assert h.view.step == 1 and h.view.status == 'pending'
    assert h.click().step == 2


def test_second_task_requires_fresh_frame_release_and_selection():
    h = Harness()
    h.answer()
    assert h.view.step == 2 and h.view.selection is None
    h.sample(turn=1)
    h.click()
    assert h.view.selection is None and h.view.status == 'pending'
    h.draw()
    h.click()
    assert h.view.selection is None and h.view.status == 'pending'


def test_deadline_is_shared_and_not_renewed():
    h = Harness(deadline=2_000_000_000)
    h.answer()
    assert h.test.deadline_ns == 2_000_000_000
    h.choose(next(i for i in range(4) if h.view.challenge.correct(i)))
    h.sample(pressed=True)
    assert h.test.sample(pressed=False, now_ns=h.test.deadline_ns).status == 'timed_out'
    assert h.test.tick(h.test.deadline_ns + 1).status == 'timed_out'


def test_timeout_without_any_input_and_at_initialization():
    h = Harness()
    assert h.test.tick(h.test.deadline_ns).status == 'timed_out'
    assert DisplayConfirmation(color=True, now_ns=100, deadline_ns=100).view.status == 'timed_out'


@pytest.mark.parametrize('args', [{'pressed': 1}, {'pressed': False, 'turn': True},
                                  {'pressed': False, 'turn': 2}])
def test_invalid_samples_rejected(args):
    h = Harness()
    with pytest.raises(ValueError):
        h.test.sample(now_ns=1, **args)
