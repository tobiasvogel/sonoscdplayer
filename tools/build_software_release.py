#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build a software-only release from committed Git files, without installing it."""

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile

# Support both direct script execution and imports by the test suite.
if __package__:
    from . import install_program
else:
    import install_program

ROOT = Path(__file__).resolve().parents[1]
VERSION_PATTERN = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')


def committed_snapshot(repo, destination):
    """Export only the installer's source roots from one immutable HEAD commit."""
    def git(*args, **kwargs):
        return subprocess.run(['git', '-C', str(repo), *args], check=True, **kwargs)

    commit = git('rev-parse', '--verify', 'HEAD^{commit}',
                 stdout=subprocess.PIPE, text=True).stdout.strip()
    roots = set(git('ls-tree', '-z', '--name-only', commit,
                    stdout=subprocess.PIPE).stdout.split(b'\0'))
    paths = [*install_program.DIRECTORIES, *install_program.REQUIRED_FILES]
    paths.extend(name for name in install_program.OPTIONAL_FILES
                 if os.fsencode(name) in roots)
    with tempfile.TemporaryFile() as stream:
        git('archive', '--format=tar', commit, '--', *paths, stdout=stream)
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode='r:') as archive:
            for member in archive:
                relative = PurePosixPath(member.name)
                if (relative.is_absolute() or '..' in relative.parts or
                        not relative.parts or relative.parts[0] not in paths or
                        '\\' in member.name):
                    raise ValueError(f'Unsafe archive path: {member.name!r}')
                extracted_path = destination.joinpath(*relative.parts)
                if member.isdir():
                    extracted_path.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    extracted_path.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(member) as source, extracted_path.open('xb') as output:
                        shutil.copyfileobj(source, output)
                    extracted_path.chmod(0o755 if member.mode & 0o111 else 0o644)
                else:
                    raise ValueError(f'Unsupported Git archive entry: {member.name!r}')
    return commit


def build_release(repo, output_dir, *, tag=None):
    """Build and verify the ZIP and SHA-256 sidecar; never replace existing assets."""
    repo, output_dir = Path(repo).resolve(), Path(output_dir).resolve()
    with tempfile.TemporaryDirectory(prefix='sonoscdplayer-release-') as temporary:
        snapshot = Path(temporary)
        commit = committed_snapshot(repo, snapshot)
        version = (snapshot / 'VERSION').read_text(encoding='utf-8').strip()
        if not VERSION_PATTERN.fullmatch(version):
            raise ValueError('VERSION must be MAJOR.MINOR.PATCH')
        if tag is not None and tag != f'v{version}':
            raise ValueError(f'Release tag {tag!r} does not match VERSION {version!r}')
        files = install_program.program_files(snapshot)
        name = f'SonosCDPlayer-v{version}-software'
        output_dir.mkdir(parents=True, exist_ok=True)
        final_zip = output_dir / (name + '.zip')
        final_checksum = output_dir / (name + '.zip.sha256')
        for path in (final_zip, final_checksum):
            if os.path.lexists(path):
                raise FileExistsError(f'Release asset already exists: {path}')
        with tempfile.TemporaryDirectory(prefix='.release-', dir=output_dir) as staging:
            archive_path = Path(staging) / final_zip.name
            checksum_path = Path(staging) / final_checksum.name
            with zipfile.ZipFile(archive_path, 'w') as archive:
                for relative in files:
                    source = snapshot / relative
                    entry = zipfile.ZipInfo(f'{name}/{relative.as_posix()}')
                    entry.create_system = 3  # Unix file permissions, including executable bits.
                    mode = 0o755 if source.stat().st_mode & 0o111 else 0o644
                    entry.external_attr = (stat.S_IFREG | mode) << 16
                    archive.writestr(entry, source.read_bytes(),
                                     compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            with zipfile.ZipFile(archive_path) as archive:
                if archive.namelist() != [f'{name}/{file_path.as_posix()}' for file_path in files]:
                    raise ValueError('ZIP file manifest differs from installer file selection')
                if archive.testzip() is not None:
                    raise ValueError('ZIP integrity check failed')
            # hashlib.file_digest needs Python 3.11; macOS ships 3.9.
            digest = hashlib.sha256()
            with archive_path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            digest = digest.hexdigest()
            checksum_path.write_text(f'{digest}  {final_zip.name}\n', encoding='ascii')
            # Publish completed files without overwriting an existing asset.
            os.link(archive_path, final_zip)
            try:
                os.link(checksum_path, final_checksum)
            except BaseException:
                final_zip.unlink()
                raise
        print(f'Packaged {len(files)} files from {commit}')
    return final_zip, final_checksum


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT,
                        help='Git repository (committed HEAD only)')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'build/releases')
    parser.add_argument('--tag', help='Require the release tag to match v<VERSION>')
    args = parser.parse_args(argv)
    try:
        assets = build_release(args.repo, args.output_dir, tag=args.tag)
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError,
            zipfile.BadZipFile) as exc:
        parser.exit(1, f'Software release: {exc}\n')
    for asset in assets:
        print(asset)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
