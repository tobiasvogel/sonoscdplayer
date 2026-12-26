"""The local web service is an explicit, standalone setup choice."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    'install_runtime_services_web', ROOT / 'tools/install_runtime_services.py')
assert SPEC is not None and SPEC.loader is not None
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


@pytest.fixture
def setup_files(tmp_path):
    rendered = tmp_path / 'rendered'
    rendered.mkdir()
    units = tmp_path / 'units'
    rules = tmp_path / 'polkit'
    target = tmp_path / installer.SYSTEMD_TARGET_UNIT
    target.write_text('[Unit]\nDescription=Target\n', encoding='utf-8')
    for name in installer.UNITS[:4]:
        (rendered / name).write_text('[Unit]\nDescription=Core\n', encoding='utf-8')
    (rendered / installer.WEB).write_text(
        '[Unit]\nDescription=Web\n', encoding='utf-8')
    for name in installer.WEB_EXTRAS:
        (rendered / name).write_text('// web extra\n', encoding='utf-8')
    return rendered, units, rules, target


def test_web_unit_is_not_implicitly_selected(setup_files):
    rendered, units, rules, target = setup_files
    files = installer.plan(rendered, units, rules, target_unit=target)
    names = {dest.name for _, dest in files}
    assert installer.WEB not in names
    assert not names & set(installer.WEB_EXTRAS)


def test_display_backup_unit_comes_with_the_web_client(setup_files):
    rendered, units, rules, target = setup_files
    (rendered / installer.PORT80).unlink()
    with pytest.raises(ValueError, match='Missing required rendered unit'):
        installer.plan(rendered, units, rules, target_unit=target, web=True)


def test_complete_install_can_opt_in_to_web(setup_files):
    rendered, units, rules, target = setup_files
    files = installer.plan(rendered, units, rules, target_unit=target, web=True)
    assert installer.WEB in {dest.name for _, dest in files}
    assert installer.SYSTEMD_TARGET_UNIT in {dest.name for _, dest in files}


def test_web_extras_are_installed_with_the_web_client(setup_files):
    rendered, units, rules, target = setup_files
    selected = installer.plan(rendered, units, rules, target_unit=target, web=True)
    names = [dest.name for _, dest in selected]
    for name in (installer.WEB, *installer.WEB_EXTRAS):
        assert name in names
    assert (rendered / installer.WEB_EXTRAS[-1], rules / installer.WEB_EXTRAS[-1]) in selected


def test_requested_web_must_exist(setup_files):
    rendered, units, rules, target = setup_files
    (rendered / installer.WEB).unlink()
    with pytest.raises(ValueError, match='Missing required rendered unit'):
        installer.plan(rendered, units, rules, target_unit=target, web=True)


def test_existing_web_unit_or_dropin_requires_review(setup_files):
    rendered, units, rules, target = setup_files
    units.mkdir()
    web = units / installer.WEB
    web.write_text('another installation', encoding='utf-8')
    with pytest.raises(ValueError, match='differs'):
        installer.plan(rendered, units, rules, target_unit=target, web=True)
    web.write_bytes((rendered / installer.WEB).read_bytes())
    (units / (installer.WEB + '.d')).mkdir()
    (units / (installer.WEB + '.d') / 'override.conf').write_text('override')
    with pytest.raises(ValueError, match='drop-ins'):
        installer.plan(rendered, units, rules, target_unit=target, web=True)


def test_preview_never_writes_files(setup_files):
    rendered, units, rules, target = setup_files
    result = subprocess.run(
        [sys.executable, str(ROOT / 'tools/install_runtime_services.py'),
         '--rendered-dir', str(rendered), '--unit-dir', str(units),
         '--polkit-dir', str(rules), '--target-unit', str(target), '--web'],
        capture_output=True, text=True, check=True)
    assert 'Preview only' in result.stdout
    assert not units.exists()
    result = subprocess.run(
        [sys.executable, str(ROOT / 'tools/install_runtime_services.py'),
         '--rendered-dir', str(rendered), '--unit-dir', str(units),
         '--polkit-dir', str(rules), '--target-unit', str(target), '--web', '--start'],
        capture_output=True, text=True)
    assert result.returncode != 0
    assert not units.exists()


def test_avahi_announcement_only_with_web_and_installed_avahi(setup_files, tmp_path):
    rendered, units, rules, target = setup_files
    announcement = ROOT / 'systemd/avahi/sonoscdplayer.service'
    avahi = tmp_path / 'avahi'
    options = dict(avahi_service=announcement, avahi_dir=avahi)
    # No avahi folder (avahi-daemon missing): nothing planned, no error.
    files = installer.plan(rendered, units, rules, target_unit=target, web=True, **options)
    assert avahi / installer.AVAHI_SERVICE not in {dest for _, dest in files}
    avahi.mkdir()
    files = installer.plan(rendered, units, rules, target_unit=target, web=True, **options)
    assert (announcement, avahi / installer.AVAHI_SERVICE) in files
    files = installer.plan(rendered, units, rules, target_unit=target, **options)
    assert avahi / installer.AVAHI_SERVICE not in {dest for _, dest in files}
    text = announcement.read_text(encoding='utf-8')
    assert '<type>_http._tcp</type>' in text and '<port>80</port>' in text
