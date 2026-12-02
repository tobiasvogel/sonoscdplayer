"""Offline rendering and presentation gate for the local display trial."""
from dataclasses import replace
from pathlib import Path
from random import Random
import subprocess
import sys

from PIL import Image
import pytest

from sonoscdplayer.ui.display_confirmation import Challenge, ConfirmationView, DisplayConfirmation
from sonoscdplayer.ui.renderers.oled_128_confirmation import (
    GRAY_BOXES, OPTION_BOXES, present_confirmation, remaining_seconds, render_confirmation,
)

ROOT = Path(__file__).resolve().parents[2]


def view(color, *, selection=None, step=1):
    task = (Challenge('identify_color', ('green', 'blue', 'red', 'yellow'), 'red')
            if color else Challenge('brightest', (119, 255, 51, 187)))
    return ConfirmationView('pending', 0, step, task, selection)


@pytest.mark.parametrize('language', ['de', 'en'])
@pytest.mark.parametrize('color', [False, True])
@pytest.mark.parametrize('selection', [None, 0, 1, 2, 3])
def test_canvas_and_selection(language, color, selection):
    image = render_confirmation(view(color, selection=selection), color=color,
                                seconds=120, language=language)
    assert image.size == (128, 128)
    assert image.mode == ('RGB' if color else 'L')
    white = (255, 255, 255) if color else 255
    black = (0, 0, 0) if color else 0
    for index, (x0, y0, x1, y1) in enumerate(OPTION_BOXES if color else GRAY_BOXES):
        assert image.getpixel((x0 + 1, y0 + 1)) == (white if index == selection else black)
        assert image.getpixel((x0, y0)) == white
        if not color:
            assert image.getpixel(((x0 + x1) // 2, (y0 + y1) // 2)) == view(False).challenge.options[index]
    if color:
        assert image.getpixel((64, 37)) == (255, 0, 0)
        # Labels and selection frames never use the answer's actual color.
        pixels = image.crop((0, 44, 128, 128)).tobytes()
        assert pixels[0::3] == pixels[1::3] == pixels[2::3]
    else:
        assert set(image.tobytes()) <= {0, 51, 119, 187, 255}


def test_blue_swatch_and_localized_text():
    first = view(True)
    blue = replace(first, challenge=replace(first.challenge, swatch='blue'))
    de = render_confirmation(blue, color=True, seconds=99, language='de')
    en = render_confirmation(blue, color=True, seconds=99, language='en')
    assert de.getpixel((64, 37)) == en.getpixel((64, 37)) == (0, 0, 255)
    assert de.tobytes() != en.tobytes()


def test_darkest_and_countdown_are_visible():
    first = view(False)
    second = replace(first, step=2, challenge=replace(first.challenge, prompt='darkest'))
    a = render_confirmation(first, color=False, seconds=120)
    b = render_confirmation(second, color=False, seconds=99)
    assert a.crop((0, 17, 128, 29)).tobytes() != b.crop((0, 17, 128, 29)).tobytes()
    assert a.crop((0, 29, 128, 38)).tobytes() != b.crop((0, 29, 128, 38)).tobytes()
    assert a.crop((0, 38, 128, 110)).tobytes() == b.crop((0, 38, 128, 110)).tobytes()


@pytest.mark.parametrize('language', ['de', 'en'])
@pytest.mark.parametrize('color', [True, False])
def test_terminal_views_are_distinct(language, color):
    images = [render_confirmation(ConfirmationView(status, 1, 2, None, None),
                                   color=color, seconds=0, language=language)
              for status in ('passed', 'failed', 'timed_out')]
    assert len({image.tobytes() for image in images}) == 3
    assert all(image.size == (128, 128) for image in images)


def test_remaining_seconds_rounds_up_and_never_goes_negative():
    assert remaining_seconds(120_000_000_000, 1) == 120
    assert remaining_seconds(120_000_000_000, 119_999_999_999) == 1
    assert remaining_seconds(120_000_000_000, 120_000_000_000) == 0
    assert remaining_seconds(120_000_000_000, 120_000_000_001) == 0


def session():
    return DisplayConfirmation(color=True, now_ns=0, deadline_ns=120_000_000_000,
                               rng=Random(42))


@pytest.mark.parametrize('result', [None, False, 1])
def test_failed_or_ambiguous_output_cannot_arm_input(result):
    test = session()
    with pytest.raises(OSError, match='not presented'):
        present_confirmation(test, color=True, language='en', show_image=lambda _: result,
                             clock_ns=lambda: 1)
    test.sample(pressed=False, now_ns=2)
    assert test.sample(pressed=False, turn=1, now_ns=3).selection is None


def test_output_exception_cannot_arm_input():
    test = session()
    def fail(_):
        raise OSError('simulated display failure')
    with pytest.raises(OSError, match='simulated'):
        present_confirmation(test, color=True, language='en', show_image=fail, clock_ns=lambda: 1)
    test.sample(pressed=False, now_ns=2)
    assert test.sample(pressed=False, turn=1, now_ns=3).selection is None


def test_render_only_does_not_acknowledge_and_successful_output_does():
    test = session()
    render_confirmation(test.view, color=True, seconds=120)
    test.sample(pressed=False, now_ns=1)
    assert test.sample(pressed=False, turn=1, now_ns=2).selection is None
    times = iter([3, 4])
    images = []
    def show(image):
        images.append(image)
        return True
    present_confirmation(test, color=True, language='en', show_image=show,
                         clock_ns=lambda: next(times))
    assert len(images) == 1
    test.sample(pressed=False, now_ns=5)
    assert test.sample(pressed=False, turn=1, now_ns=6).selection == 0


def test_timeout_during_output_cannot_arm_input():
    test = session()
    times = iter([1, test.deadline_ns])
    result = present_confirmation(test, color=True, language='en', show_image=lambda _: True,
                                  clock_ns=lambda: next(times))
    assert result.status == 'timed_out'
    assert test.sample(pressed=False, now_ns=test.deadline_ns + 1).status == 'timed_out'


def test_preview_cli_writes_only_eight_pngs(tmp_path):
    subprocess.run([sys.executable, str(ROOT / 'tools/preview_display_confirmation.py'),
                    '--output-dir', str(tmp_path), '--language', 'de'], check=True)
    assert len(list(tmp_path.iterdir())) == 8
    for path in tmp_path.iterdir():
        with Image.open(path) as image:
            assert image.format == 'PNG' and image.size == (128, 128)
            assert image.mode == ('RGB' if path.name.startswith('color') else 'L')
