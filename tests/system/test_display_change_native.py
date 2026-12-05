"""Offline native swap instructions with the real generated frame table."""
import os
from pathlib import Path
import re
import shutil
import subprocess

from PIL import Image
import pytest

from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.displays.runtime import backend_for
from sonoscdplayer.ui.i18n import available_languages
from sonoscdplayer.ui.renderers.oled_128_display_change import render_display_change
from tools.build_display_splash import frame_bytes
from tools.build_shutdown_renderer import c_identifier, generate
from tools.display_config import render_header
from tools.native_display_metadata import matches_swap_metadata

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / 'src/native/shutdown'


def embedded(header, phase, language):
    name = f'shutdown_frame_{phase}_{c_identifier(language)}'
    match = re.search(rf'static const uint8_t {name}\[\d+\] = \{{(.*?)\}};',
                      header, re.S)
    assert match is not None, name
    return bytes(int(value, 16) for value in re.findall(r'0x([0-9a-f]{2})', match[1]))


@pytest.fixture(scope='module', params=[('ssd1327', 0), ('ssd1351', 0), ('ssd1351', 90)])
def native_build(request, tmp_path_factory):
    controller, rotation = request.param
    config = DisplayPins(controller=controller, rotation=rotation,
                         dc_pin=22, rst_pin=27, spi_hz=4_000_000,
                         color_order='bgr' if rotation else 'rgb')
    spec = backend_for(controller)
    directory = tmp_path_factory.mktemp(controller)
    artwork = directory / 'artwork.png'
    Image.new('RGB', (128, 128), 'black').save(artwork)
    header = directory / 'shutdown_frames.h'
    (directory / 'display_config.h').write_text(render_header(config), encoding='ascii')
    generate(artwork, artwork, artwork, artwork, header, controller,
             language='de', display_config=config)
    size = 32768 if spec.color else 8192
    mock = directory / 'mock.c'
    mock.write_text(f'''
#include "display_backend.h"
#include <stdio.h>
static int show(const uint8_t *data, size_t length) {{
    return fwrite(data, 1, length, stdout) == length ? 0 : -1;
}}
const display_backend_t shutdown_display_backend = {{
    "mock", 128, 128, {size}, "{spec.pixel_format}", show
}};
''', encoding='ascii')
    binaries = {}
    for filename in ('display_shutdown', 'final_shutdown_hook'):
        exe = directory / filename
        subprocess.run([shutil.which('cc') or 'cc', '-std=c11', '-Wall', '-Wextra',
                        '-Werror', '-I' + str(NATIVE), '-I' + str(directory),
                        str(NATIVE / (filename + '.c')), str(mock), '-o', str(exe)],
                       check=True, capture_output=True)
        binaries[filename] = exe
    return config, header.read_text(encoding='ascii'), binaries


def run_native(build, tmp_path, phase, *, language=None, dry_run=False,
               program='display_shutdown'):
    _, _, binaries = build
    if language is not None:
        import json
        (tmp_path / 'ui.json').write_text(json.dumps({'version': 1, 'language': language}),
                                         encoding='utf-8')
    args = [str(binaries[program]), phase]
    if dry_run:
        args.append('--dry-run')
    return subprocess.run(args, capture_output=True, timeout=5,
                          env=os.environ | {'SONOSCDPLAYER_STATE_DIR': str(tmp_path)})


@pytest.mark.parametrize('language', available_languages())
def test_embedded_and_selected_frame_matches_python(native_build, tmp_path, language):
    phase = 'swap_wait'
    config, header, _ = native_build
    expected = frame_bytes(render_display_change(
        phase, color=backend_for(config.controller).color, language=language), config)
    assert embedded(header, phase, language) == expected
    result = run_native(native_build, tmp_path, phase, language=language)
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_dry_run_uses_fallback_without_writing(native_build, tmp_path):
    phase = 'swap_wait'
    result = run_native(native_build, tmp_path, phase, language='xx', dry_run=True)
    assert result.returncode == 0, result.stderr
    assert f'phase={phase} language=de '.encode() in result.stdout
    assert len(result.stdout) < 256
    config, _, _ = native_build
    # The mock uses its own backend name. All build settings are real.
    output = result.stdout.decode('ascii').replace('backend=mock', 'backend=' + config.controller)
    assert matches_swap_metadata(output, config, backend_for(config.controller))


def test_inconsistent_transport_header_rejects_even_normal_output(native_build, tmp_path):
    config, header, binaries = native_build
    original = binaries['display_shutdown'].parent
    (tmp_path / 'shutdown_frames.h').write_text(header, encoding='ascii')
    (tmp_path / 'display_config.h').write_text(
        render_header(config).replace('OLED_DC_PIN 22u', 'OLED_DC_PIN 25u'), encoding='ascii')
    executable = tmp_path / 'mismatched'
    subprocess.run([shutil.which('cc') or 'cc', '-std=c11', '-Wall', '-Wextra',
                    '-Werror', '-I' + str(NATIVE), '-I' + str(tmp_path),
                    str(NATIVE / 'display_shutdown.c'), str(original / 'mock.c'),
                    '-o', str(executable)], check=True, capture_output=True)
    for args in [('swap_wait', '--dry-run'), ('wait',)]:
        result = subprocess.run([str(executable), *args], capture_output=True, timeout=5)
        assert result.returncode == 1
        assert b'configuration mismatch' in result.stderr
        assert not result.stdout


@pytest.mark.parametrize('phase', ['safe', 'confirmed', 'prepare', 'rollback', 'return_wait', 'unknown'])
def test_unapproved_native_phase_rejected(native_build, tmp_path, phase):
    result = run_native(native_build, tmp_path, phase)
    assert result.returncode == 2
    assert not result.stdout


@pytest.mark.parametrize('action,phase', [('poweroff', 'final'), ('reboot', 'reboot')])
def test_ordinary_hook_never_selects_swap_frame(native_build, tmp_path, action, phase):
    _, header, _ = native_build
    result = run_native(native_build, tmp_path, action, language='en',
                        program='final_shutdown_hook')
    assert result.returncode == 0, result.stderr
    assert result.stdout == embedded(header, phase, 'en')
    assert result.stdout != embedded(header, 'swap_wait', 'en')


def test_return_frame_not_embedded(native_build):
    _, header, _ = native_build
    assert 'return_wait' not in header


def test_return_phase_rejected_even_in_dry_run(native_build, tmp_path):
    result = run_native(native_build, tmp_path, 'return_wait', dry_run=True)
    assert result.returncode == 2
    assert not result.stdout
