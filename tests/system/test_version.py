"""One version number, visible in the player status."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from sonoscdplayer.system import version

ROOT = Path(__file__).resolve().parents[2]


class VersionTests(unittest.TestCase):
    def test_version_file_is_valid_and_in_the_changelog(self):
        number = version.release()
        self.assertRegex(number, r'^\d+\.\d+\.\d+')
        self.assertIn(f'## {number}', (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8'))

    def test_unreadable_or_bad_version_is_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(version.release(Path(tmp)), 'unknown')
            (Path(tmp) / 'VERSION').write_text('next\n')
            self.assertEqual(version.release(Path(tmp)), 'unknown')
            self.assertIsNone(version.commit(Path(tmp)))      # not a git checkout

    @unittest.skipUnless(shutil.which('git'), 'git not installed')
    def test_commit_is_read_when_the_checkout_belongs_to_another_user(self):
        # Installed under /opt by root, the services run as another user: git
        # refuses such a checkout unless it is marked safe. git's own test switch
        # makes every checkout look foreign, so no second user is needed here.
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                subprocess.run(['git', '-C', tmp, *args], check=True, capture_output=True,
                               env={**os.environ, 'GIT_TEST_ASSUME_DIFFERENT_OWNER': '0'})
            git('init', '-q')
            (Path(tmp) / 'VERSION').write_text('1.2.3\n')
            git('add', 'VERSION')
            git('-c', 'user.name=test', '-c', 'user.email=test@example.invalid',
                'commit', '-q', '-m', 'first')
            foreign_owner = {'GIT_TEST_ASSUME_DIFFERENT_OWNER': '1'}
            with unittest.mock.patch.dict(os.environ, foreign_owner):
                refused = subprocess.run(['git', '-C', tmp, 'rev-parse', 'HEAD'],
                                         capture_output=True, text=True)
                if refused.returncode == 0:
                    self.skipTest('this git version does not check the owner')
                self.assertRegex(version.commit(Path(tmp)) or '', r'^[0-9a-f]{7}$')

    def test_command_line(self):
        out = subprocess.run([sys.executable, '-m', 'sonoscdplayer.system.version'],
                             cwd=ROOT / 'src', capture_output=True, text=True, check=True).stdout
        self.assertTrue(out.startswith('SonosCDPlayer ' + version.release()))


if __name__ == '__main__':
    unittest.main()
