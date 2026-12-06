"""Native identity preflight using a harmless compiled metadata-only fixture."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tools import verify_shutdown_renderer as verifier
from tools.backup_shutdown_migration import create_backup
from tools.plan_shutdown_migration import RENDERER, plan_migration
from test_plan_shutdown_migration import RECORD, GUARDED

CONFIG = SimpleNamespace(controller='ssd1327', interface='spi', spi_bus=0,
                         spi_device=0, dc_pin=25, rst_pin=24, spi_hz=2000000,
                         rotation=0, color_order='rgb')
SPEC = SimpleNamespace(controller='ssd1327', color=False, pixel_format='gray4-packed')


@pytest.fixture
def binary(tmp_path):
    cc = shutil.which('cc')
    if cc is None:
        pytest.skip('C compiler unavailable')
    source = tmp_path / 'fixture.c'
    source.write_text('#include <stdio.h>\n#include <string.h>\n'
                      'int main(int n, char **a) {\n'
                      'if(n != 3 || strcmp(a[1], "swap_wait") || '
                      'strcmp(a[2], "--dry-run")) return 2;\n'
                      'puts("' + RECORD + '"); return 0; }\n')
    path = tmp_path / 'fixture'
    subprocess.run([cc, str(source), '-o', str(path)], check=True)
    return path


def test_sealed_execution(binary):
    assert verifier._sealed_dry_run(binary.read_bytes()).strip() == RECORD


def test_reject_untrusted_build_parent(binary):
    with pytest.raises(ValueError, match='unsafe build directory'):
        verifier._read_reviewed(binary, sha256(binary.read_bytes()).hexdigest())


def test_bad_digest(binary):
    with pytest.raises(ValueError, match='digest'):
        verifier._read_reviewed(binary, 'invalid')


def test_symlink(binary):
    link = binary.with_name('link')
    link.symlink_to(binary)
    with pytest.raises(ValueError, match='canonical'):
        verifier._read_reviewed(link, sha256(binary.read_bytes()).hexdigest())


def test_metadata_mismatch(binary, monkeypatch):
    monkeypatch.setattr(verifier, '_read_reviewed', lambda *args: binary.read_bytes())
    config = SimpleNamespace(**{**vars(CONFIG), 'dc_pin': 22})
    with pytest.raises(ValueError, match='metadata'):
        verifier.verify_renderer(binary, reviewed_sha256='unused', config=config, spec=SPEC)


def test_verified_install(binary, tmp_path, monkeypatch):
    data = binary.read_bytes()
    root, parent = tmp_path / 'root', tmp_path / 'backups'
    root.mkdir(mode=0o700)
    parent.mkdir(mode=0o700)
    (root / RENDERER).parent.mkdir(parents=True)
    changes = plan_migration(root, renderer=data, dry_run=RECORD, config=CONFIG,
                             spec=SPEC, guarded_hook=GUARDED, reviewed_originals={})
    backup = create_backup(root, parent, changes)
    # The temporary fixture is not a root-controlled build. Simulate only the
    # reviewed-source boundary; execute the actual sealed native fixture.
    def read(path, digest):
        assert digest == sha256(data).hexdigest()
        return data
    monkeypatch.setattr(verifier, '_read_reviewed', read)
    options = dict(renderer_path=binary, reviewed_sha256=sha256(data).hexdigest(),
                   config=CONFIG, spec=SPEC, guarded_hook=GUARDED, reviewed_originals={})
    assert verifier.install_verified_simulated(root, backup, **options) == (RENDERER,)
    assert not (root / RENDERER).exists()
    verifier.install_verified_simulated(root, backup, authorize=True, **options)
    assert (root / RENDERER).read_bytes() == data


def test_host_root_rejected_before_execution(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('must not execute')
    monkeypatch.setattr(verifier, 'verify_renderer', forbidden)
    with pytest.raises(ValueError, match='simulated root'):
        verifier.install_verified_simulated('/', Path('/unused'), renderer_path='unused',
            reviewed_sha256='unused', config=CONFIG, spec=SPEC, guarded_hook=GUARDED,
            reviewed_originals={}, authorize=True)


def test_different_reviewed_binary_rejected_by_backup(binary, tmp_path, monkeypatch):
    data = binary.read_bytes()
    root, parent = tmp_path / 'root', tmp_path / 'backups'
    root.mkdir(mode=0o700)
    parent.mkdir(mode=0o700)
    (root / RENDERER).parent.mkdir(parents=True)
    changes = plan_migration(root, renderer=data, dry_run=RECORD, config=CONFIG,
                             spec=SPEC, guarded_hook=GUARDED, reviewed_originals={})
    backup = create_backup(root, parent, changes)
    # ELF permits trailing bytes. This second artifact prints exactly the same
    # valid record but has a different digest and is not the backed-up plan.
    different = data + b'changed'
    monkeypatch.setattr(verifier, '_read_reviewed', lambda *args: different)
    with pytest.raises(ValueError, match='replacement differs'):
        verifier.install_verified_simulated(root, backup, renderer_path=binary,
            reviewed_sha256=sha256(different).hexdigest(), config=CONFIG, spec=SPEC,
            guarded_hook=GUARDED, reviewed_originals={}, authorize=True)
    assert not (root / RENDERER).exists()
    assert list(parent.iterdir()) == [backup]
