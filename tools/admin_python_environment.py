"""Offline publication and verification of a reviewed administrative venv.

The caller and OS Python installation (including stdlib and native libraries)
are trusted separately. Never run this module from the candidate environment.
No candidate executable, package installer, service or hardware is invoked.
Administrators must exclude concurrent non-cooperating modifications.
"""
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

from tools import install_display_transition as bundle

MANIFEST = 'environment-manifest.json'
MAX_FILES = 20000
MAX_TOTAL = 512 * 1024 * 1024
MAX_FILE = 64 * 1024 * 1024


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ValueError('expected lowercase SHA-256 digest required')
    return value


def _read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        bundle._trusted(before)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                before.st_size > MAX_FILE):
            raise ValueError('unsafe environment file: ' + str(path))
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(MAX_FILE + 1)
        after = os.fstat(fd)
        if (len(data) != before.st_size or len(data) > MAX_FILE or
                (before.st_ctime_ns, before.st_mtime_ns, before.st_size) !=
                (after.st_ctime_ns, after.st_mtime_ns, after.st_size)):
            raise ValueError('environment file changed during read')
        return data, stat.S_IMODE(before.st_mode)
    finally:
        os.close(fd)


def _config(data, base):
    fields = {}
    for line in data.decode('utf-8').splitlines():
        key, sep, value = line.partition('=')
        key, value = key.strip(), value.strip()
        if not sep or key in fields or key not in (
                'home', 'include-system-site-packages', 'version', 'executable', 'command'):
            raise ValueError('invalid pyvenv.cfg')
        fields[key] = value
    if (fields.get('home') != str(base.parent) or
            fields.get('include-system-site-packages') != 'false' or
            fields.get('executable', str(base)) != str(base) or
            not re.fullmatch(r'3\.(?:11|12|13|14)\.\d+', fields.get('version', ''))):
        raise ValueError('venv must use reviewed base Python without system packages')
    return '.'.join(fields['version'].split('.')[:2])


def _inventory(root, base_python, *, installed=False):
    root, base = Path(root), Path(base_python)
    bundle._ancestors(root, trusted=True)
    bundle._ancestors(base.parent, trusted=True)
    base_data, base_mode = _read(base)
    if not base_data.startswith(b'\x7fELF') or base_mode != 0o755:
        raise ValueError('base Python must be a regular executable ELF')
    cfg, _ = _read(root / 'pyvenv.cfg')
    version = _config(cfg, base)
    if base.name != 'python' + version:
        raise ValueError('use the canonical versioned base Python path')
    records, dirs, total = [], [], 0
    pending = [root]
    while pending:
        directory = pending.pop()
        info = directory.lstat()
        bundle._trusted(info)
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o755:
            raise ValueError('unsafe environment directory: ' + str(directory))
        dirs.append(directory.relative_to(root).as_posix())
        for path in sorted(directory.iterdir()):
            name = path.relative_to(root).as_posix()
            if name == MANIFEST and installed:
                continue
            if (name == MANIFEST or path.suffix in ('.pth', '.pyc', '.pyo') or
                    path.name in ('__pycache__', 'sitecustomize.py', 'usercustomize.py',
                                  'sitecustomize', 'usercustomize') or
                    path.name.startswith(('sitecustomize.', 'usercustomize.'))):
                raise ValueError('unsupported environment entry: ' + name)
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode):
                data, mode = _read(path)
                if mode not in (0o644, 0o755):
                    raise ValueError('unexpected environment file mode: ' + name)
                if name.startswith('bin/') and (name not in (
                        'bin/python', 'bin/python3', 'bin/python' + version) or
                        data != base_data or mode != 0o755):
                    raise ValueError('unexpected interpreter or executable: ' + name)
                records.append(dict(path=name, mode=mode, size=len(data),
                                    sha256=hashlib.sha256(data).hexdigest()))
                total += len(data)
            else:
                raise ValueError('unsupported environment entry: ' + name)
            if len(records) + len(dirs) + len(pending) > MAX_FILES or total > MAX_TOTAL:
                raise ValueError('environment exceeds limits')
    names = {r['path'] for r in records}
    if 'bin/python' not in names or 'pyvenv.cfg' not in names or (
            'lib/python' + version + '/site-packages') not in dirs:
        raise ValueError('incomplete Python environment')
    # Only standard venv roots, no arbitrary top-level import locations.
    if any(n.split('/')[0] not in ('bin', 'lib', 'include', 'pyvenv.cfg')
           for n in (names | set(dirs)) - {'.'}):
        raise ValueError('unexpected environment root entry')
    site = 'lib/python' + version + '/site-packages'
    if any(n.startswith('lib/') and not (n == 'lib/python' + version or
               n == site or n.startswith(site + '/')) for n in names | set(dirs)):
        raise ValueError('unexpected library outside site-packages')
    return (json.dumps(dict(version=1, base_python=str(base),
                            base_sha256=hashlib.sha256(base_data).hexdigest(),
                            directories=sorted(dirs), files=sorted(records, key=lambda r: r['path'])),
                       sort_keys=True, indent=2) + '\n').encode()


def preview_environment(source, base_python):
    """Read-only canonical inventory for independent administrator review."""
    return _inventory(source, base_python)


def verify_environment(root, base_python, expected_digest):
    """Verify without importing or executing any candidate code."""
    expected_digest = _digest(expected_digest)
    root = Path(root)
    canonical = _inventory(root, base_python, installed=True)
    actual = hashlib.sha256(canonical).hexdigest()
    if not hmac.compare_digest(actual, expected_digest):
        raise ValueError('environment differs from reviewed digest')
    saved, mode = _read(root / MANIFEST)
    if mode != 0o600 or saved != canonical:
        raise ValueError('environment manifest differs from canonical inventory')
    if _inventory(root, base_python, installed=True) != canonical:
        raise ValueError('environment changed during verification')
    return actual


def install_environment(source, destination, base_python, expected_digest, *,
                        expected_code_digest, apply=False):
    """Publish once into a verified code tree; default is read-only preview."""
    from tools.verify_admin_deployment import verify_code_deployment
    destination, source = Path(destination), Path(source)
    expected_digest = _digest(expected_digest)
    canonical = preview_environment(source, base_python)
    if hashlib.sha256(canonical).hexdigest() != expected_digest:
        raise ValueError('environment differs from reviewed digest')
    verify_code_deployment(destination, expected_code_digest)
    if not apply:
        return expected_digest
    if os.geteuid() != 0:
        raise PermissionError('environment installation requires root')
    fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        verify_code_deployment(destination, expected_code_digest)
        target = destination / 'venv'
        work = Path(tempfile.mkdtemp(prefix='.admin-venv-', dir=destination.parent))
        try:
            # Copy only paths from our own freshly generated inventory.
            inventory = json.loads(canonical)
            for name in sorted(inventory['directories'], key=lambda n: (n.count('/'), n)):
                path = work / name
                path.mkdir(parents=True, exist_ok=True)
                path.chmod(0o755)
            for record in inventory['files']:
                data, mode = _read(source / record['path'])
                if (mode != record['mode'] or len(data) != record['size'] or
                        hashlib.sha256(data).hexdigest() != record['sha256']):
                    raise ValueError('source changed during environment installation')
                bundle._write(work / record['path'], data, mode)
            if preview_environment(source, base_python) != canonical:
                raise ValueError('source changed during environment installation')
            bundle._write(work / MANIFEST, canonical, 0o600)
            for name in sorted(inventory['directories'], key=lambda n: (n.count('/'), n), reverse=True):
                bundle._sync_dir(work / name)
            bundle._sync_dir(work)
            verify_environment(work, base_python, expected_digest)
            verify_code_deployment(destination, expected_code_digest)
            if os.path.lexists(target):
                raise FileExistsError('existing environment requires explicit migration')
            os.rename(work, target)
            bundle._sync_dir(destination)
            os.fsync(fd)
            verify_code_deployment(destination, expected_code_digest,
                                   base_python=base_python, expected_environment_digest=expected_digest)
        finally:
            if work.exists():
                shutil.rmtree(work)
    finally:
        os.close(fd)
    return expected_digest
