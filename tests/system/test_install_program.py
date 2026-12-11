"""First-install program deployment, without touching the real /opt tree."""
import importlib.util
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('install_program', ROOT / 'tools/install_program.py')
program = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(program)


class ProgramInstallationTests(unittest.TestCase):
    def setUp(self):
        # /tmp is intentionally not trusted as an installation ancestor.
        # Keep tests isolated there and replace only the ancestor check.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = self.base / 'download with spaces'
        self.destination = self.base / 'installed'
        for name in program.DIRECTORIES:
            (self.source / name).mkdir(parents=True)
        for name in program.REQUIRED_FILES + program.REQUIRED_ENTRIES:
            self.write(name, b'software')
        self.write('src/sonoscdplayer/assets/cover.png', b'asset')
        self.write('src/sonoscdplayer/metadata/language_rules_data/de.toml', b'rules')
        self.write('scripts/sonoscdplayer-launcher', b'#!/bin/sh\n')
        (self.source / 'scripts/sonoscdplayer-launcher').chmod(0o777)
        checker = patch.object(program, 'check_root_directory')
        checker.start()
        self.addCleanup(checker.stop)

    def write(self, name, data=b'local'):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_preview_does_not_create_destination(self):
        before = sorted(self.base.rglob('*'))
        self.assertIn('Would install', program.install_program(self.source, self.destination))
        self.assertEqual(before, sorted(self.base.rglob('*')))

    def test_excludes_development_and_local_files(self):
        excluded = ('3d-model/case.step', 'pcbs/board.kicad_pcb', '.git/HEAD',
                    '.venv/bin/python', 'tests/test_example.py', 'build/output',
                    'src/__pycache__/module.pyc', 'src/.env', 'src/config-local.toml',
                    'src/player.toml', 'config/player.toml', 'tools/output.log',
                    'src/native/apds9306/service/apds9306d',
                    'src/native/apds9306/apds9306', 'src/sample.wav')
        for name in excluded:
            self.write(name)
        files = program.program_files(self.source)
        self.assertFalse(set(map(Path, excluded)) & set(files))
        self.assertIn(Path('src/sonoscdplayer/assets/cover.png'), files)
        self.assertIn(Path('src/sonoscdplayer/metadata/language_rules_data/de.toml'), files)
        self.assertIn(Path('config/player.example.toml'), files)

    def test_incomplete_source_is_refused(self):
        (self.source / 'scripts/setup.sh').unlink()
        with self.assertRaisesRegex(ValueError, 'Missing software files'):
            program.install_program(self.source, self.destination)
        self.assertFalse(self.destination.exists())

    def test_existing_destination_is_not_replaced(self):
        self.destination.mkdir()
        marker = self.destination / 'keep'
        marker.write_bytes(b'existing')
        for apply in (False, True):
            with self.assertRaisesRegex(ValueError, 'already exists'):
                program.install_program(self.source, self.destination, apply=apply)
        self.assertEqual(marker.read_bytes(), b'existing')

    def test_dangling_destination_symlink_is_refused(self):
        self.destination.symlink_to(self.base / 'missing')
        with self.assertRaisesRegex(ValueError, 'non-symlink'):
            program.install_program(self.source, self.destination)
        self.assertTrue(self.destination.is_symlink())

    def test_symlink_file_is_refused(self):
        (self.source / 'tools/link.py').symlink_to(self.source / 'LICENSE')
        with self.assertRaisesRegex(ValueError, 'regular software file'):
            program.install_program(self.source, self.destination)

    def test_symlink_directory_is_refused(self):
        (self.source / 'tools/link').symlink_to(self.source / 'src', target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'Symlink in software tree'):
            program.install_program(self.source, self.destination)

    def test_nested_destination_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'separate trees'):
            program.install_program(self.source, self.source / 'installed')

    def test_non_root_apply_is_refused(self):
        with patch.object(program.os, 'geteuid', return_value=1000):
            with self.assertRaisesRegex(ValueError, 'requires root'):
                program.install_program(self.source, self.destination, apply=True)
        self.assertFalse(self.destination.exists())

    @unittest.skipUnless(os.geteuid() == 0, 'requires root to verify real ownership')
    def test_copy_survives_source_removal_and_can_be_reused(self):
        program.install_program(self.source, self.destination, apply=True)
        shutil.rmtree(self.source)
        self.assertEqual((self.destination / 'src/sonoscdplayer/assets/cover.png').read_bytes(), b'asset')
        for path in self.destination.rglob('*'):
            info = path.stat()
            self.assertEqual((info.st_uid, info.st_gid), (0, 0))
            self.assertIn(stat.S_IMODE(info.st_mode), (0o644, 0o755))
        self.assertEqual(stat.S_IMODE((self.destination / 'scripts/sonoscdplayer-launcher').stat().st_mode), 0o755)
        self.assertIn('Using installed program', program.install_program(self.destination, self.destination))

    @unittest.skipUnless(os.geteuid() == 0, 'requires root for actual file installation')
    def test_failed_copy_leaves_no_destination_or_staging(self):
        with patch.object(program.shutil, 'copyfile', side_effect=OSError('copy failed')):
            with self.assertRaisesRegex(OSError, 'copy failed'):
                program.install_program(self.source, self.destination, apply=True)
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.base.glob('.sonoscdplayer-*')), [])

    @unittest.skipUnless(os.geteuid() == 0, 'requires root for actual file installation')
    def test_writable_installed_software_is_refused(self):
        program.install_program(self.source, self.destination, apply=True)
        (self.destination / 'requirements.txt').chmod(0o666)
        with self.assertRaisesRegex(ValueError, 'Root-owned non-writable software'):
            program.install_program(self.destination, self.destination)


class ProgramUpdateTests(unittest.TestCase):
    """Replacing an installed release; the environment and build output stay."""
    setUp = ProgramInstallationTests.setUp
    write = ProgramInstallationTests.write

    def install_old(self):
        program.install_program(self.source, self.destination, apply=True)
        (self.destination / '.venv/bin').mkdir(parents=True)
        (self.destination / '.venv/bin/python').write_bytes(b'venv')
        (self.destination / 'build/raspberrypi-utils-x').mkdir(parents=True)
        (self.destination / 'tools/removed_in_new_version.py').write_bytes(b'old')
        self.write('VERSION', b'new')

    @unittest.skipUnless(os.geteuid() == 0, 'requires root for actual file installation')
    def test_update_replaces_program_and_keeps_environment(self):
        self.install_old()
        self.assertIn('Would replace', program.update_program(self.source, self.destination))
        self.assertIn('Replaced', program.update_program(self.source, self.destination, apply=True))
        self.assertEqual((self.destination / 'VERSION').read_bytes(), b'new')
        self.assertEqual((self.destination / '.venv/bin/python').read_bytes(), b'venv')
        self.assertTrue((self.destination / 'build/raspberrypi-utils-x').is_dir())
        self.assertFalse((self.destination / 'tools/removed_in_new_version.py').exists())
        self.assertEqual(list(self.base.glob('.sonoscdplayer-*')), [])

    @unittest.skipUnless(os.geteuid() == 0, 'requires root for actual file installation')
    def test_failed_swap_restores_old_program_and_environment(self):
        self.install_old()
        real_rename = Path.rename

        def rename(path, target):
            if path.name == 'program':
                raise OSError('swap failed')
            return real_rename(path, target)
        with patch.object(Path, 'rename', rename):
            with self.assertRaisesRegex(OSError, 'swap failed'):
                program.update_program(self.source, self.destination, apply=True)
        self.assertEqual((self.destination / 'VERSION').read_bytes(), b'software')
        self.assertEqual((self.destination / '.venv/bin/python').read_bytes(), b'venv')
        self.assertTrue((self.destination / 'tools/removed_in_new_version.py').exists())
        self.assertEqual(list(self.base.glob('.sonoscdplayer-*')), [])

    def test_git_checkout_and_foreign_trees_are_refused(self):
        self.destination.mkdir()
        with self.assertRaisesRegex(ValueError, 'not installed by setup'):
            program.update_program(self.source, self.destination)
        (self.destination / '.git').mkdir()
        with self.assertRaisesRegex(ValueError, 'git pull'):
            program.update_program(self.source, self.destination)
        with self.assertRaisesRegex(ValueError, 'No installation'):
            program.update_program(self.source, self.base / 'missing')
        with self.assertRaisesRegex(ValueError, 'from the new software'):
            program.update_program(self.destination, self.destination)


if __name__ == '__main__':
    unittest.main()
