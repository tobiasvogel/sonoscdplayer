"""Exercise release packaging with a disposable Git repository, never a device."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import build_software_release as release
from tools import install_program


class SoftwareReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.output = self.base / 'assets'
        self.git('init', '-q')
        self.git('config', 'user.name', 'Release test')
        self.git('config', 'user.email', 'test@example.invalid')
        for name in install_program.DIRECTORIES:
            (self.repo / name).mkdir()
        for name in install_program.REQUIRED_ENTRIES + install_program.REQUIRED_FILES:
            self.write(name, b'example\n')
        self.write('VERSION', b'1.2.3\n')
        self.write('README.md', b'readme\n')
        self.write('CHANGELOG.md', b'changelog\n')
        self.write('scripts/launcher', b'#!/bin/sh\n').chmod(0o755)
        self.write('src/sonoscdplayer/assets/screens/display.png', b'asset')
        self.write('src/sonoscdplayer/ui/i18n/locales/de.json', b'{}')
        self.write('src/sonoscdplayer/metadata/language_rules_data/de.toml', b'rules')
        self.write('src/native/shutdown/display_shutdown.c', b'c source')
        self.write('systemd/polkit/50-sonoscdplayer-power.rules', b'rule')
        self.excluded = ('3d-model/case.step', 'pcbs/board.kicad_pcb',
                         'tests/test_runtime.py', 'src/__pycache__/example.pyc',
                         'src/native/apds9306/service/apds9306d',
                         'config/player.toml', 'tools/output.log',
                         'src/sonoscdplayer/assets/working.xcf', 'build/output')
        for name in self.excluded:
            self.write(name, b'not software')
        self.commit()

    def write(self, name, data):
        target = self.repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args],
                              check=True, capture_output=True, text=True)

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'fixture')

    def build(self, **kwargs):
        return release.build_release(self.repo, self.output, **kwargs)

    def test_zip_round_trip_matches_installer_manifest_and_bytes(self):
        archive_path, checksum = self.build(tag='v1.2.3')
        self.assertEqual(archive_path.name, 'SonosCDPlayer-v1.2.3-software.zip')
        self.assertEqual(checksum.name, archive_path.name + '.sha256')
        extracted = self.base / 'unpacked'
        root = extracted / archive_path.stem
        with zipfile.ZipFile(archive_path) as archive:
            self.assertIsNone(archive.testzip())
            expected = install_program.program_files(self.repo)
            self.assertEqual(archive.namelist(),
                             [f'{root.name}/{p.as_posix()}' for p in expected])
            archive.extractall(extracted)
        self.assertEqual(install_program.program_files(root), expected)
        for path in expected:
            self.assertEqual((root / path).read_bytes(), (self.repo / path).read_bytes())
        for path in self.excluded:
            self.assertFalse((root / path).exists(), path)
        self.assertFalse((root / '.git').exists())

    def test_executable_permissions_and_checksum(self):
        archive_path, checksum = self.build()
        with zipfile.ZipFile(archive_path) as archive:
            executable = archive.getinfo(f'{archive_path.stem}/scripts/launcher')
            regular = archive.getinfo(f'{archive_path.stem}/VERSION')
            self.assertEqual(stat.S_IMODE(executable.external_attr >> 16), 0o755)
            self.assertEqual(stat.S_IMODE(regular.external_attr >> 16), 0o644)
        digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        self.assertEqual(checksum.read_text(), f'{digest}  {archive_path.name}\n')

    def test_only_committed_contents_are_used(self):
        self.write('tools/local_notes.md', b'private local data')
        self.write('scripts/setup.sh', b'local change')
        self.write('VERSION', b'9.9.9\n')
        self.git('add', 'scripts/setup.sh')  # staged changes must also be ignored
        archive_path, _ = self.build()
        with zipfile.ZipFile(archive_path) as archive:
            self.assertNotIn(f'{archive_path.stem}/tools/local_notes.md', archive.namelist())
            self.assertEqual(archive.read(f'{archive_path.stem}/scripts/setup.sh'), b'example\n')
            self.assertEqual(archive.read(f'{archive_path.stem}/VERSION'), b'1.2.3\n')

    def test_repeated_build_is_identical(self):
        first, first_hash = self.build()
        second, second_hash = release.build_release(self.repo, self.base / 'second')
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(first_hash.read_bytes(), second_hash.read_bytes())

    def test_wrong_tag_leaves_no_assets(self):
        with self.assertRaisesRegex(ValueError, 'does not match VERSION'):
            self.build(tag='v1.2.4')
        self.assertFalse(self.output.exists())

    def test_invalid_version_is_refused(self):
        self.write('VERSION', b'../unexpected\n')
        self.commit()
        with self.assertRaisesRegex(ValueError, 'MAJOR.MINOR.PATCH'):
            self.build()
        self.assertFalse(self.output.exists())

    def test_missing_required_file_is_refused(self):
        (self.repo / 'tools/setup_runtime_access.py').unlink()
        self.commit()
        with self.assertRaisesRegex(ValueError, 'Missing software files'):
            self.build()
        self.assertFalse(self.output.exists())

    def test_symlink_is_refused(self):
        (self.repo / 'tools/link').symlink_to('../VERSION')
        self.commit()
        with self.assertRaisesRegex(ValueError, 'Unsupported Git archive entry'):
            self.build()
        self.assertFalse(self.output.exists())

    def test_existing_assets_are_not_overwritten(self):
        first, checksum = self.build()
        before = first.read_bytes(), checksum.read_bytes()
        with self.assertRaisesRegex(FileExistsError, 'already exists'):
            self.build()
        self.assertEqual((first.read_bytes(), checksum.read_bytes()), before)
        self.assertEqual(set(self.output.iterdir()), {first, checksum})

    def test_sidecar_publish_failure_cleans_up_new_zip(self):
        original_link = os.link

        def fail_checksum(source, target):
            if target.suffix == '.sha256':
                raise OSError('simulated publication failure')
            original_link(source, target)

        with patch.object(release.os, 'link', side_effect=fail_checksum):
            with self.assertRaisesRegex(OSError, 'simulated publication failure'):
                self.build()
        self.assertEqual(list(self.output.iterdir()), [])

    def test_missing_optional_docs_are_allowed(self):
        (self.repo / 'README.md').unlink()
        (self.repo / 'CHANGELOG.md').unlink()
        self.commit()
        archive_path, _ = self.build()
        with zipfile.ZipFile(archive_path) as archive:
            self.assertNotIn(f'{archive_path.stem}/README.md', archive.namelist())


if __name__ == '__main__':
    unittest.main()
