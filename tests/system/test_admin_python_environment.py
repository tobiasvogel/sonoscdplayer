"""Administrative environment publication without candidate execution."""
import hashlib
import os
from pathlib import Path
import subprocess

import pytest

from tools import admin_python_environment as env
from tools import install_display_transition as bundle
from tools.verify_admin_deployment import verify_code_deployment


@pytest.fixture
def setup(tmp_path, monkeypatch):
    # Simulate root ownership and allow the test's /tmp ancestors only.
    ancestors = bundle._ancestors
    monkeypatch.setattr(bundle, '_ancestors',
                        lambda path, *, trusted: ancestors(path, trusted=False))
    def trusted(info):
        if info.st_mode & 0o7022:
            raise ValueError('unsafe test mode')
    monkeypatch.setattr(bundle, '_trusted', trusted)
    monkeypatch.setattr(bundle.os, 'geteuid', lambda: 0)
    export = tmp_path / 'export'
    for name in bundle.REQUIRED:
        path = export / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    code_digest = bundle.digest(bundle.plan(export))
    dest = bundle.install(export, tmp_path / 'admin', code_digest)
    base = tmp_path / 'python3.11'
    base.write_bytes(b'\x7fELF test interpreter')
    base.chmod(0o755)
    source = tmp_path / 'reviewed'
    (source / 'bin').mkdir(parents=True)
    (source / 'lib/python3.11/site-packages').mkdir(parents=True)
    (source / 'bin/python').write_bytes(base.read_bytes())
    (source / 'bin/python').chmod(0o755)
    (source / 'pyvenv.cfg').write_text(
        f'home = {base.parent}\ninclude-system-site-packages = false\nversion = 3.11.2\n')
    (source / 'lib/python3.11/site-packages/example.py').write_text('raise RuntimeError()\n')
    for path in source.rglob('*'):
        if path.is_dir():
            path.chmod(0o755)
        elif path.name != 'python':
            path.chmod(0o644)
    source.chmod(0o755)
    digest = hashlib.sha256(env.preview_environment(source, base)).hexdigest()
    return source, dest, base, digest, code_digest


def install(setup, apply=True):
    source, dest, base, digest, code_digest = setup
    return env.install_environment(source, dest, base, digest,
                                   expected_code_digest=code_digest, apply=apply)


def verify(setup):
    _, dest, base, digest, code_digest = setup
    return verify_code_deployment(dest, code_digest, base_python=base,
                                  expected_environment_digest=digest)


def test_preview_and_install(setup):
    _, dest, _, digest, code_digest = setup
    assert install(setup, apply=False) == digest
    assert not (dest / 'venv').exists()
    assert install(setup) == digest
    assert verify(setup) == code_digest
    with pytest.raises(ValueError):
        verify_code_deployment(dest, code_digest)
    with pytest.raises(ValueError):
        install(setup)


@pytest.mark.parametrize('kind', ['payload', 'manifest', 'extra', 'missing', 'mode',
                                  'base', 'symlink', 'hardlink', 'directory', 'cfg'])
def test_modified_environment(setup, kind):
    _, dest, base, _, _ = setup
    install(setup)
    root = dest / 'venv'
    package = root / 'lib/python3.11/site-packages/example.py'
    if kind == 'payload':
        package.write_text('modified')
    elif kind == 'manifest':
        (root / env.MANIFEST).write_text('{}')
    elif kind == 'extra':
        (package.parent / 'extra.py').write_text('extra')
    elif kind == 'missing':
        package.unlink()
    elif kind == 'mode':
        package.chmod(0o666)
    elif kind == 'base':
        base.write_bytes(b'\x7fELF changed')
    elif kind == 'symlink':
        package.unlink()
        package.symlink_to(base)
    elif kind == 'hardlink':
        os.link(package, package.parent / 'alias.py')
    elif kind == 'directory':
        package.parent.chmod(0o775)
    else:
        (root / 'pyvenv.cfg').write_text('home = /untrusted\n')
    with pytest.raises((ValueError, OSError)):
        verify(setup)


@pytest.mark.parametrize('name', ['startup.pth', 'sitecustomize.py', 'usercustomize.py',
                                  'stale.pyc', 'sitecustomize', 'sitecustomize.so'])
def test_startup_hooks_refused(setup, name):
    source, _, base, _, _ = setup
    (source / 'lib/python3.11/site-packages' / name).write_text('unexpected')
    with pytest.raises(ValueError, match='unsupported'):
        env.preview_environment(source, base)


def test_system_packages_refused(setup):
    source, _, base, _, _ = setup
    path = source / 'pyvenv.cfg'
    path.write_text(path.read_text().replace('false', 'true'))
    with pytest.raises(ValueError, match='system packages'):
        env.preview_environment(source, base)


def test_different_interpreter_refused(setup):
    source, _, base, _, _ = setup
    (source / 'bin/python').write_bytes(b'\x7fELF different')
    with pytest.raises(ValueError, match='interpreter'):
        env.preview_environment(source, base)


def test_changed_source_refused(setup):
    source, dest, _, _, _ = setup
    (source / 'lib/python3.11/site-packages/example.py').write_text('changed')
    with pytest.raises(ValueError, match='reviewed digest'):
        install(setup)
    assert not (dest / 'venv').exists()


def test_failed_write_not_published(setup, monkeypatch):
    _, dest, _, _, _ = setup
    def fail(*args):
        raise OSError('simulated failure')
    monkeypatch.setattr(bundle, '_write', fail)
    with pytest.raises(OSError, match='simulated'):
        install(setup)
    assert not (dest / 'venv').exists()
    assert not list(dest.parent.glob('.admin-venv-*'))


def test_unprivileged_apply_refused(setup, monkeypatch):
    _, dest, _, _, _ = setup
    monkeypatch.setattr(bundle.os, 'geteuid', lambda: 1000)
    with pytest.raises(PermissionError):
        install(setup)
    assert not (dest / 'venv').exists()


def test_missing_environment_refused(setup):
    with pytest.raises(OSError):
        verify(setup)


def test_real_os_venv(setup, tmp_path):
    _, dest, _, _, code_digest = setup
    base = Path('/usr/bin/python3').resolve()
    if not base.is_file():
        pytest.skip('OS Python not available')
    source = tmp_path / 'real-venv'
    subprocess.run([str(base), '-I', '-B', '-m', 'venv', '--copies',
                    '--without-pip', str(source)], check=True)
    # Only interpreter aliases are needed; generated launch scripts embed
    # the staging path and are deliberately not deployed.
    for path in (source / 'bin').iterdir():
        if not path.name.startswith('python'):
            path.unlink()
    for name in ('lib64', '.gitignore'):
        path = source / name
        if os.path.lexists(path):
            path.unlink()
    site = next((source / 'lib').glob('python*/site-packages'))
    (site / 'reviewed_example.py').write_text('VALUE = 42\n')
    canonical = env.preview_environment(source, base)
    digest = hashlib.sha256(canonical).hexdigest()
    env.install_environment(source, dest, base, digest,
                            expected_code_digest=code_digest, apply=True)
    assert verify_code_deployment(dest, code_digest, base_python=base,
                                  expected_environment_digest=digest) == code_digest
    result = subprocess.run([str(dest / 'venv/bin/python'), '-I', '-B', '-c',
                             'import sys, reviewed_example; assert reviewed_example.VALUE == 42; print(sys.prefix)'], check=True,
                            capture_output=True, text=True)
    assert result.stdout.strip() == str(dest / 'venv')
    assert verify_code_deployment(dest, code_digest, base_python=base,
                                  expected_environment_digest=digest) == code_digest
