"""Wizard coverage of Sonos timing and display text rendering settings."""
import importlib.util
from pathlib import Path
import tomllib

import pytest

from sonoscdplayer.sonos.network_config import request_timeout_from_config
from sonoscdplayer.sonos.network_timing import TimingDiagnostics

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('wizard_timing_ui', ROOT / 'tools/configure.py')
wizard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wizard)


@pytest.fixture
def references():
    return (tomllib.loads(wizard.REFERENCE.read_text(encoding='utf-8')),
            tomllib.loads(wizard.UI_REFERENCE.read_text(encoding='utf-8')))


def test_missing_fields_use_runtime_defaults(references):
    player, ui = references
    values = wizard.existing_values({'streaming': {'max_buffer_mib': 16}}, player)
    assert values['sonos', 'request_timeout_seconds'] == request_timeout_from_config({})
    assert values['sonos', 'timing_diagnostics'] is False
    assert values['sonos', 'timing_threshold_seconds'] == TimingDiagnostics.from_config({}).threshold
    assert wizard.existing_ui_values({}, ui)['ui', 'use_antialiasing'] is False


@pytest.mark.parametrize('key,value', [
    ('request_timeout_seconds', 0), ('request_timeout_seconds', 31),
    ('request_timeout_seconds', True), ('request_timeout_seconds', float('nan')),
    ('timing_threshold_seconds', -1), ('timing_threshold_seconds', 61),
    ('timing_threshold_seconds', float('inf')), ('timing_threshold_seconds', '2'),
    ('timing_diagnostics', 1),
])
def test_invalid_sonos_values_are_rejected(references, key, value):
    player, _ = references
    parsed = {'streaming': {'max_buffer_mib': 16}, 'sonos': {key: value}}
    with pytest.raises(ValueError):
        wizard.existing_values(parsed, player)
    with pytest.raises(ValueError):
        if key == 'request_timeout_seconds':
            request_timeout_from_config(parsed)
        else:
            TimingDiagnostics.from_config(parsed)


@pytest.mark.parametrize('value', [0, 1, 'true', None])
def test_invalid_antialiasing_values_are_rejected(references, value):
    with pytest.raises(ValueError):
        wizard.existing_ui_values({'ui': {'use_antialiasing': value}}, references[1])


def test_sonos_menu_stages_decimal_seconds_and_diagnostics(references):
    player, _ = references
    current = wizard.existing_values({'streaming': {'max_buffer_mib': 16}}, player)
    answers = iter(['3', '1', 'k', 'nan', '31', '12.5', 'yes', 'inf', '-1', '0.5', '11', 'y'])
    changes = wizard.interactive_choices(current, 100, read=lambda _: next(answers), out=lambda _: None)
    assert changes == {('sonos', 'request_timeout_seconds'): 12.5,
                       ('sonos', 'timing_diagnostics'): True,
                       ('sonos', 'timing_threshold_seconds'): 0.5}
    parsed = tomllib.loads(wizard.replace_values('[streaming]\nmax_buffer_mib = 16\n', changes))
    assert request_timeout_from_config(parsed) == 12.5
    assert TimingDiagnostics.from_config(parsed).enabled is True
    assert TimingDiagnostics.from_config(parsed).threshold == 0.5


def test_ui_menu_stages_antialiasing(references, tmp_path):
    player, ui = references
    raw = '[streaming]\nmax_buffer_mib = 16\n'
    ui_raw = '[ui]\nlanguage = "de" # keep\n'
    current = wizard.existing_values(tomllib.loads(raw), player)
    ui_current = wizard.existing_ui_values(tomllib.loads(ui_raw), ui)
    answers = iter(['8', 'k', 'yes', 'k', 'k', '11', 'y'])
    changes = wizard.interactive_choices(current, 100, ui_current=ui_current,
                                         read=lambda _: next(answers), out=lambda _: None)
    assert changes == {('ui', 'use_antialiasing'): True}
    path, updated, reference, services = wizard.plan_update(
        changes, current, ui_current, player_path=tmp_path / 'player.toml',
        ui_path=tmp_path / 'ui.toml', player_toml_text=raw, ui_toml_text=ui_raw)
    assert path.name == 'ui.toml'
    assert tomllib.loads(updated)['ui']['use_antialiasing'] is True
    assert '# keep' in updated
    assert reference == wizard.UI_REFERENCE
    assert services == list(wizard.UI_SERVICES)


def test_ui_menu_offers_the_available_themes(references, tmp_path, monkeypatch):
    player, ui = references
    monkeypatch.setenv('SONOSCDPLAYER_CONFIG_DIR', str(tmp_path))
    (tmp_path / 'themes').mkdir()
    (tmp_path / 'themes' / 'mine.toml').write_text('name = "Mine"\n[colors]\naccent = "#3B82F6"\n')
    assert wizard.theme_names() == ('blue', 'default', 'high-contrast', 'mine')
    raw = '[streaming]\nmax_buffer_mib = 16\n'
    ui_raw = '[ui]\nlanguage = "de"\n'
    current = wizard.existing_values(tomllib.loads(raw), player)
    ui_current = wizard.existing_ui_values(tomllib.loads(ui_raw), ui)
    assert ui_current[('ui', 'theme')] == 'default'
    shown = []
    answers = iter(['8', 'k', 'k', 'red', 'mine', 'k', '11', 'y'])
    changes = wizard.interactive_choices(current, 100, ui_current=ui_current,
                                         read=lambda _: next(answers), out=shown.append)
    assert changes == {('ui', 'theme'): 'mine'}
    assert 'Choose one of: blue, default, high-contrast, mine' in shown
    _, updated, _, _ = wizard.plan_update(
        changes, current, ui_current, player_path=tmp_path / 'player.toml',
        ui_path=tmp_path / 'ui.toml', player_toml_text=raw, ui_toml_text=ui_raw)
    assert tomllib.loads(updated)['ui']['theme'] == 'mine'
    with pytest.raises(ValueError):
        wizard.existing_ui_values({'ui': {'theme': '../etc'}}, ui)


def test_swap_accepts_integer_seconds_but_not_boolean(references):
    player, _ = references
    swap = wizard.load_swap()
    raw = '[streaming]\nmax_buffer_mib = 16\n[sonos]\nrequest_timeout_seconds = 20\ntiming_threshold_seconds = 1\n'
    parsed = tomllib.loads(raw)
    current = wizard.existing_values(parsed, player)
    assert current['sonos', 'request_timeout_seconds'] == 20
    assert not swap.compare(parsed, player)[1]
    parsed['sonos']['request_timeout_seconds'] = True
    assert 'sonos.request_timeout_seconds' in swap.compare(parsed, player)[1]
