#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check runtime imports and grant only the hardware groups used by the services."""
import argparse
import grp
import os
from pathlib import Path
import pwd
import shutil
import subprocess

GROUPS = ('gpio', 'spi', 'cdrom')
SYSTEM_IMPORTS = ('RPi.GPIO',)
VENV_IMPORTS = ('RPi.GPIO', 'spidev', 'PIL.Image', 'soco')
COMMANDS = ('cdparanoia', 'cd-info', 'sg_start', 'sdparm')


def missing_groups(user):
    account = pwd.getpwnam(user)
    gids = set(os.getgrouplist(user, account.pw_gid))
    if account.pw_uid == 0 or 0 in gids:
        raise ValueError('Service account must not have UID or GID 0')
    groups = [(name, grp.getgrnam(name).gr_gid) for name in GROUPS]
    if any(gid == 0 for _, gid in groups):
        raise ValueError('Hardware groups must not have GID 0')
    return tuple(name for name, gid in groups if gid not in gids)


def configure(user, venv):
    if os.geteuid() != 0:
        raise ValueError('Runtime setup requires root')
    missing = missing_groups(user)
    for command in COMMANDS + ('runuser', 'usermod'):
        if shutil.which(command) is None:
            raise ValueError(f'Missing runtime command: {command}')
    # Import as the actual service user, not root. No GPIO or device is opened.
    for python, modules in (('/usr/bin/python3', SYSTEM_IMPORTS),
                            (str(Path(venv) / 'bin/python'), VENV_IMPORTS)):
        code = '; '.join('import ' + module for module in modules)
        subprocess.run(['runuser', '-u', user, '--', python, '-I', '-B', '-c', code], check=True)
    if missing:
        subprocess.run(['usermod', '-a', '-G', ','.join(missing), '--', user], check=True)
        if missing_groups(user):
            raise ValueError('Hardware group membership could not be verified')
    print('Runtime imports and hardware group memberships verified.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--service-user', required=True)
    parser.add_argument('--venv', type=Path, required=True)
    parser.add_argument('--apply', action='store_true', required=True)
    args = parser.parse_args(argv)
    try:
        configure(args.service_user, args.venv)
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'Runtime setup: {exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
