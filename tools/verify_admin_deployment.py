"""Read-only verification of the reviewed administrative code deployment.

Run from a separately trusted administrative interpreter and code location.
This does not verify or provision a Python environment, authorize execution,
or activate any service. Administrators must serialize changes to the tree.
"""
import hashlib
import hmac
import os
from pathlib import Path
import re
import stat

from tools import install_display_transition as bundle


def _directory(path, mode):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('not a real deployment directory: ' + str(path))
    bundle._trusted(info)
    if stat.S_IMODE(info.st_mode) != mode:
        raise ValueError('unexpected deployment directory mode: ' + str(path))


def _file(path, mode):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('unsafe deployment file: ' + str(path))
    bundle._trusted(info)
    if stat.S_IMODE(info.st_mode) != mode:
        raise ValueError('unexpected deployment file mode: ' + str(path))


def verify_code_deployment(destination, expected_digest):
    """Return the verified bundle digest, not a runtime readiness permit.

    The expected digest must come from independent administrative review,
    never from the installed manifest itself. Version 1 manifests are checked
    byte for byte against a newly generated canonical manifest, avoiding any
    interpretation of paths or other untrusted JSON fields.
    """
    if not isinstance(expected_digest, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_digest):
        raise ValueError('expected lowercase SHA-256 digest required')
    root = Path(destination)
    bundle._ancestors(root, trusted=True)
    _directory(root, 0o700)
    manifest_path = root / bundle.MANIFEST
    _file(manifest_path, 0o600)
    entries = bundle.plan(root, trusted=True)
    canonical = bundle.manifest(entries)
    actual_digest = hashlib.sha256(canonical).hexdigest()
    if not hmac.compare_digest(actual_digest, expected_digest):
        raise ValueError('deployment differs from reviewed digest')
    if bundle._read(manifest_path, trusted=True)[0] != canonical:
        raise ValueError('deployment manifest differs from canonical inventory')

    # Include every directory and file, even outside the three export trees.
    # Version 1 has no environment manifest: reject a venv until separately
    # verified environment support is implemented.
    files = {Path(entry.name): entry.mode for entry in entries}
    files[Path(bundle.MANIFEST)] = 0o600
    directories = {parent for path in files for parent in path.parents
                   if parent != Path('.')}
    seen = set()
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            relative = path.relative_to(root)
            if relative in directories:
                _directory(path, 0o755)
                pending.append(path)
            elif relative in files:
                _file(path, files[relative])
            else:
                raise ValueError('unexpected deployment entry: ' + str(relative))
            seen.add(relative)
    if seen != set(files) | directories:
        raise ValueError('incomplete deployment inventory')
    if (bundle.plan(root, trusted=True) != entries or
            bundle._read(manifest_path, trusted=True)[0] != canonical):
        raise ValueError('deployment changed during verification')
    return actual_digest
