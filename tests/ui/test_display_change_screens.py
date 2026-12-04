"""Offline display change screens; no shutdown or hardware access."""
from pathlib import Path
import subprocess
import sys

from PIL import Image
import pytest

from sonoscdplayer.ui.i18n import Translator, available_languages
from sonoscdplayer.ui.renderers.oled_128_display_change import PHASES, render_display_change


@pytest.mark.parametrize('phase', PHASES)
@pytest.mark.parametrize('language', available_languages())
def test_both_backends_render_same_neutral_pixels(phase, language):
    gray = render_display_change(phase, color=False, language=language)
    rgb = render_display_change(phase, color=True, language=language)
    assert gray.size == rgb.size == (128, 128)
    assert gray.mode == 'L' and rgb.mode == 'RGB'
    assert set(gray.tobytes()) == {0, 255}
    assert rgb.tobytes() == gray.convert('RGB').tobytes()
    assert gray.crop((3, 57, 125, 125)).getbbox() is not None


@pytest.mark.parametrize('language', available_languages())
def test_distinct_phases(language):
    assert len({render_display_change(p, color=False, language=language).tobytes()
                for p in PHASES}) == len(PHASES)


@pytest.mark.parametrize('phase', ['swap_wait', 'return_wait'])
@pytest.mark.parametrize('language,wait,condition', [
    ('de', 'Shutdown abwarten.', 'Dann Strom trennen.'),
    ('en', 'shutdown.', 'Then unplug power.'),
])
def test_late_instruction_is_conditional(phase, language, wait, condition):
    tr = Translator(language).tr
    assert tr(f'displaychange.{phase}.line2') == wait
    assert tr(f'displaychange.{phase}.line3') == condition


@pytest.mark.parametrize('phase', ['prepare', 'rollback'])
@pytest.mark.parametrize('language,warning', [('de', 'NICHT trennen!'), ('en', 'DO NOT unplug!')])
def test_early_screen_warns_against_unplug(phase, language, warning):
    assert Translator(language).tr(f'displaychange.{phase}.line4') == warning


@pytest.mark.parametrize('phase', ['safe', 'final', 'unknown', None])
def test_no_unconditional_safe_phase(phase):
    with pytest.raises(ValueError):
        render_display_change(phase, color=False)


def test_requires_boolean_capability():
    with pytest.raises(ValueError):
        render_display_change('prepare', color=1)


def test_preview_cli(tmp_path):
    root = Path(__file__).resolve().parents[2]
    subprocess.run([sys.executable, str(root / 'tools/preview_display_change.py'),
                    '--output-dir', str(tmp_path), '--language', 'en'], check=True)
    assert len(list(tmp_path.glob('*.png'))) == 10
    for path in tmp_path.glob('*.png'):
        with Image.open(path) as image:
            assert image.size == (128, 128)
