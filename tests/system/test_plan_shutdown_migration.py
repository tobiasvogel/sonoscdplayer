"""Offline migration planning; no real system services or native execution."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.plan_shutdown_migration import HOOK_DIR, RENDERER, plan_migration
from hashlib import sha256

HOOK = HOOK_DIR + '/sonoscdplayer-final-screen'
OLD = b'\x7fELFold'
NEW = b'\x7fELFnew'
GUARDED = (Path(__file__).resolve().parents[2] /
           'systemd/display-transition-gate/late-shutdown-hook').read_bytes()
RECORD = ('phase=swap_wait language=de backend=ssd1327 128x128 '
          'format=gray4-packed size=8192 config_version=1 interface=spi '
          'spi_bus=0 spi_device=0 dc_pin=25 rst_pin=24 spi_hz=2000000 '
          'rotation=0 color_order=rgb')


def put(root, name, data, mode=0o755):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return path


def plan(root, **overrides):
    options = dict(renderer=NEW, dry_run=RECORD, guarded_hook=GUARDED,
                   config=SimpleNamespace(controller='ssd1327', interface='spi',
                       spi_bus=0, spi_device=0, dc_pin=25, rst_pin=24,
                       spi_hz=2000000, rotation=0, color_order='rgb'),
                   spec=SimpleNamespace(controller='ssd1327', color=False,
                                        pixel_format='gray4-packed'),
                   reviewed_originals={})
    options.update(overrides)
    return plan_migration(root, **options)


@pytest.mark.parametrize('old_hook', [OLD, b'#!/bin/sh\nexit 0\n'])
def test_reviewed_migration_keeps_originals(tmp_path, old_hook):
    a = put(tmp_path, RENDERER, OLD)
    b = put(tmp_path, HOOK, old_hook)
    result = plan(tmp_path, reviewed_originals={RENDERER: sha256(OLD).hexdigest(),
                                               HOOK: sha256(old_hook).hexdigest()})
    assert [(c.path, c.original.data, c.replacement) for c in result] == [
        (RENDERER, OLD, NEW), (HOOK, old_hook, GUARDED)]
    assert a.read_bytes() == OLD and b.read_bytes() == old_hook
    assert result[1].original.mode == 0o755


def test_missing_renderer_no_hook(tmp_path):
    result = plan(tmp_path)
    assert len(result) == 1 and result[0].path == RENDERER
    assert result[0].original is None
    assert not list(tmp_path.iterdir())


def test_already_migrated(tmp_path):
    put(tmp_path, RENDERER, NEW)
    put(tmp_path, HOOK, GUARDED)
    assert plan(tmp_path) == ()


@pytest.mark.parametrize('record', ['', RECORD.replace('dc_pin=25', 'dc_pin=22')])
def test_bad_metadata(tmp_path, record):
    with pytest.raises(ValueError, match='metadata'):
        plan(tmp_path, dry_run=record)


def test_unreviewed_original(tmp_path):
    put(tmp_path, HOOK, OLD)
    with pytest.raises(ValueError, match='unreviewed'):
        plan(tmp_path)


def test_multiple_hooks(tmp_path):
    put(tmp_path, HOOK, OLD)
    put(tmp_path, HOOK + '-extra', OLD)
    with pytest.raises(ValueError, match='multiple'):
        plan(tmp_path)


def test_disabled_hook(tmp_path):
    put(tmp_path, HOOK, GUARDED, 0o644)
    with pytest.raises(ValueError, match='mode'):
        plan(tmp_path)


def test_exitrd(tmp_path):
    put(tmp_path, 'run/initramfs/shutdown', OLD)
    with pytest.raises(ValueError, match='exitrd'):
        plan(tmp_path)


def test_symlink(tmp_path):
    path = put(tmp_path, HOOK, OLD)
    path.unlink()
    path.symlink_to(tmp_path / 'missing')
    with pytest.raises(OSError):
        plan(tmp_path)


def test_unknown_format_even_if_reviewed(tmp_path):
    data = b'unknown'
    put(tmp_path, HOOK, data)
    with pytest.raises(ValueError, match='format'):
        plan(tmp_path, reviewed_originals={HOOK: sha256(data).hexdigest()})
