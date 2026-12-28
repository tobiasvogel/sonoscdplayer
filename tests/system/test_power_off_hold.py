"""Last shutdown stage (power_off_hold.c) and its staging script, offline."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'src/native/shutdown/power_off_hold.c'
STAGER = ROOT / 'tools/stage_power_off_hold.sh'
UNIT = ROOT / 'systemd/sonoscdplayer-power-off-hold.service'


def build_hold_program(directory):
    """Dynamically linked test build (the installed one is static)."""
    program = Path(directory) / 'sonoscdplayer-power-off-hold'
    subprocess.run([shutil.which('cc') or 'cc', '-std=c11', '-Wall', '-Wextra', '-Werror',
                    str(SOURCE), '-o', str(program)], check=True)
    return program


class PowerOffHoldProgramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.program = build_hold_program(cls.directory.name)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def final_action(self, verb):
        return subprocess.run([str(self.program), verb, '--dry-run'], capture_output=True,
                              text=True, timeout=5, check=True).stdout.strip()

    def test_only_poweroff_holds_until_unplugged(self):
        self.assertEqual(self.final_action('poweroff'), 'verb=poweroff action=hold-until-unplugged')
        self.assertEqual(self.final_action('reboot'), 'verb=reboot action=restart')
        self.assertEqual(self.final_action('halt'), 'verb=halt action=halt')
        self.assertEqual(self.final_action('kexec'), 'verb=kexec action=kexec')

    def test_unknown_action_restarts_instead_of_staying_on(self):
        self.assertEqual(self.final_action('exit'), 'verb=exit action=restart')

    def test_refuses_to_run_outside_pid1(self):
        result = subprocess.run([str(self.program), 'poweroff'], capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 2)


class StagePowerOffHoldTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'run').mkdir()
        libexec = self.root / 'usr/local/libexec'
        libexec.mkdir(parents=True)
        self.installed = libexec / 'sonoscdplayer-power-off-hold'
        shutil.copy2(build_hold_program(directory.name), self.installed)
        self.staged = self.root / 'run/initramfs/shutdown'

    def stage(self, *args):
        return subprocess.run(
            ['sh', str(STAGER), *args], capture_output=True, text=True, timeout=10,
            env=os.environ | {'SONOSCDPLAYER_STAGE_ROOT': str(self.root),
                              'SONOSCDPLAYER_STAGE_WITHOUT_MOUNT': '1'})

    def test_stages_program_and_switch_root_directories(self):
        result = self.stage()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.staged.read_bytes(), self.installed.read_bytes())
        for directory in ('oldroot', 'dev', 'proc', 'sys', 'run'):
            self.assertTrue((self.staged.parent / directory).is_dir(), directory)
        self.assertIn('already staged', self.stage().stdout)

    def test_leaves_a_foreign_program_alone(self):
        self.staged.parent.mkdir(parents=True)
        self.staged.write_bytes(b'#!/bin/sh\nexit 0\n')
        result = self.stage()
        self.assertEqual(result.returncode, 0)
        self.assertIn('another program', result.stderr)
        self.assertEqual(self.staged.read_bytes(), b'#!/bin/sh\nexit 0\n')

    def test_replaces_an_older_version_of_its_own(self):
        self.assertEqual(self.stage().returncode, 0)
        # Update the installation, leaving the previously staged file intact.
        self.installed.write_bytes(b'#!/bin/sh\nexit 0\n')
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.staged.read_bytes(), self.installed.read_bytes())

    def test_foreign_replacement_survives_restage_and_unstage(self):
        self.assertEqual(self.stage().returncode, 0)
        foreign = b'#!/bin/sh\n# another shutdown program\nexit 0\n'
        self.staged.write_bytes(foreign)
        for args in ((), ('--unstage',)):
            with self.subTest(args=args):
                result = self.stage(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.staged.read_bytes(), foreign)

    def test_dangling_shutdown_symlink_is_left_alone(self):
        self.staged.parent.mkdir(parents=True)
        self.staged.symlink_to('other-shutdown')
        self.assertEqual(self.stage().returncode, 0)
        self.assertTrue(self.staged.is_symlink())

    def test_unstage_removes_only_our_program_even_when_disabled(self):
        self.assertEqual(self.stage().returncode, 0)
        self.installed.chmod(0o644)
        result = self.stage('--unstage')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.staged.exists())
        self.assertFalse((self.staged.parent / '.sonoscdplayer-power-off-hold').exists())

    def test_empty_legacy_marker_cannot_authorize_replacing_a_foreign_file(self):
        self.assertEqual(self.stage().returncode, 0)
        (self.staged.parent / '.sonoscdplayer-power-off-hold').write_bytes(b'')
        self.staged.write_bytes(b'other')
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.staged.read_bytes(), b'other')

    def test_legacy_marker_upgrades_while_the_installed_program_still_matches(self):
        self.assertEqual(self.stage().returncode, 0)
        marker = self.staged.parent / '.sonoscdplayer-power-off-hold'
        marker.write_bytes(b'')
        self.assertEqual(self.stage().returncode, 0)
        self.assertTrue(marker.read_bytes())
        self.installed.write_bytes(b'#!/bin/sh\nexit 0\n')
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.staged.read_bytes(), self.installed.read_bytes())

    def test_without_installed_program_nothing_is_staged(self):
        self.installed.unlink()
        self.assertEqual(self.stage().returncode, 0)
        self.assertFalse(self.staged.exists())


class PowerOffHoldUnitTests(unittest.TestCase):
    def test_unit_stages_only_with_final_screen_and_never_unstages(self):
        text = UNIT.read_text(encoding='utf-8')
        self.assertIn('ExecStart=/usr/local/libexec/sonoscdplayer-stage-power-off-hold', text)
        self.assertIn('ConditionFileIsExecutable=/usr/lib/systemd/system-shutdown/'
                      'sonoscdplayer-final-screen', text)
        self.assertNotIn('\nExecStop', text)


if __name__ == '__main__':
    unittest.main()
