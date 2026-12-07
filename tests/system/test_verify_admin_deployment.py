"""Administrative code verification, using only temporary deployments."""
import os

import pytest

from tools import install_display_transition as bundle
from tools.verify_admin_deployment import verify_code_deployment


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    for name in bundle.REQUIRED:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    # Simulate ownership and /tmp ancestor policy, retaining real mode checks
    # in the verifier and real filesystem operations throughout.
    ancestors = bundle._ancestors
    monkeypatch.setattr(bundle, '_ancestors',
                        lambda path, *, trusted: ancestors(path, trusted=False))
    monkeypatch.setattr(bundle, '_trusted', lambda info: None)
    monkeypatch.setattr(bundle.os, 'geteuid', lambda: 0)
    digest = bundle.digest(bundle.plan(source))
    root = bundle.install(source, tmp_path / 'admin', digest)
    return root, digest


def test_valid_deployment_read_only(deployment):
    root, digest = deployment
    before = {p: (p.stat().st_mtime_ns, p.stat().st_mode) for p in root.rglob('*')}
    assert verify_code_deployment(root, digest) == digest
    assert before == {p: (p.stat().st_mtime_ns, p.stat().st_mode) for p in root.rglob('*')}


@pytest.mark.parametrize('kind', ['payload', 'manifest', 'mode', 'root_mode',
                                  'dir_mode', 'extra', 'venv', 'symlink',
                                  'hardlink', 'missing', 'digest', 'empty_dir'])
def test_rejects_invalid_deployment(deployment, kind):
    root, digest = deployment
    target = root / bundle.REQUIRED[0]
    if kind == 'payload':
        target.write_text('changed')
    elif kind == 'manifest':
        (root / bundle.MANIFEST).write_text('{"version":1,"files":[]}')
    elif kind == 'mode':
        target.chmod(0o640)
    elif kind == 'root_mode':
        root.chmod(0o755)
    elif kind == 'dir_mode':
        target.parent.chmod(0o750)
    elif kind == 'extra':
        (root / 'unexpected.py').write_text('extra')
    elif kind == 'venv':
        (root / 'venv').mkdir()
    elif kind == 'symlink':
        target.unlink()
        target.symlink_to(root / bundle.MANIFEST)
    elif kind == 'hardlink':
        os.link(target, root / 'alias')
    elif kind == 'missing':
        target.unlink()
    elif kind == 'digest':
        digest = '0' * 64
    else:
        (root / 'tools/empty').mkdir()
    with pytest.raises((ValueError, OSError)):
        verify_code_deployment(root, digest)


def test_invalid_digest(deployment):
    root, _ = deployment
    with pytest.raises(ValueError, match='SHA-256'):
        verify_code_deployment(root, '../manifest')
