"""Setup runtime checks without real accounts, devices or system mutations."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import subprocess
from tools import setup_runtime_access as access


class RuntimeAccessTests(TestCase):
    def test_missing_groups(self):
        with patch.object(access.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=1000, pw_gid=1000)), \
                patch.object(access.os, 'getgrouplist', return_value=[1000, 101]), \
                patch.object(access.grp, 'getgrnam', side_effect=lambda name: SimpleNamespace(gr_gid={'gpio': 101, 'spi': 102, 'cdrom': 103}[name])):
            self.assertEqual(access.missing_groups('music'), ('spi', 'cdrom'))

    def test_root_group_refused(self):
        with patch.object(access.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=1000, pw_gid=1000)), \
                patch.object(access.os, 'getgrouplist', return_value=[1000, 0]):
            with self.assertRaisesRegex(ValueError, 'GID 0'):
                access.missing_groups('music')

    def test_checks_both_interpreters_and_appends_only_missing(self):
        with patch.object(access.os, 'geteuid', return_value=0), \
                patch.object(access, 'missing_groups', side_effect=[('spi',), ()]), \
                patch.object(access.shutil, 'which', return_value='/bin/mock'), \
                patch.object(access.subprocess, 'run') as run:
            access.configure('music', '/opt/sonoscdplayer/.venv')
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual(commands[0][:5], ['runuser', '-u', 'music', '--', '/usr/bin/python3'])
            self.assertEqual(commands[1][4], '/opt/sonoscdplayer/.venv/bin/python')
            self.assertIn('import spidev', commands[1][-1])
            self.assertEqual(commands[2], ['usermod', '-a', '-G', 'spi', '--', 'music'])

    def test_import_failure_does_not_change_groups(self):
        with patch.object(access.os, 'geteuid', return_value=0), \
                patch.object(access, 'missing_groups', return_value=('spi',)), \
                patch.object(access.shutil, 'which', return_value='/bin/mock'), \
                patch.object(access.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'python')) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                access.configure('music', '/opt/sonoscdplayer/.venv')
            self.assertEqual(run.call_count, 1)

    def test_existing_groups_unchanged(self):
        with patch.object(access.os, 'geteuid', return_value=0), \
                patch.object(access, 'missing_groups', return_value=()), \
                patch.object(access.shutil, 'which', return_value='/bin/mock'), \
                patch.object(access.subprocess, 'run') as run:
            access.configure('music', '/opt/sonoscdplayer/.venv')
            self.assertEqual(run.call_count, 2)

    def test_missing_command_fails_before_mutation(self):
        with patch.object(access.os, 'geteuid', return_value=0), \
                patch.object(access, 'missing_groups', return_value=('spi',)), \
                patch.object(access.shutil, 'which', return_value=None), \
                patch.object(access.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'Missing runtime command'):
                access.configure('music', '/opt/sonoscdplayer/.venv')
            run.assert_not_called()


class ScreenIntegrationTests(TestCase):
    def setUp(self):
        import os
        from pathlib import Path
        import shutil
        import sys
        import tempfile

        self.root = Path(__file__).resolve().parents[2]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = self.base / 'program'
        self.tools = self.source / 'tools'
        self.tools.mkdir(parents=True)
        shutil.copyfile(self.root / 'tools/install_screens.sh', self.tools / 'install_screens.sh')
        (self.tools / 'setup_preflight.py').write_text("print('ordinary')\n")
        (self.tools / 'boot_config.py').write_text("print('unchanged')\n")
        # Controller and whether boot/shutdown screens exist for it.
        self.screens_supported = self.tools / 'screens_supported'
        self.screens_supported.write_text('yes')
        (self.tools / 'display_config.py').write_text(
            "import pathlib, sys\n"
            "here = pathlib.Path(sys.argv[0]).parent\n"
            "print((here / 'screens_supported').read_text() "
            "if {'--boot-splash', '--shutdown-screens'} & set(sys.argv) else 'ssd1327')\n")
        (self.tools / 'build_shutdown_renderer.sh').write_text('echo BUILT >> "$TEST_LOG"\n')
        self.dest = self.base / 'system'
        self.renderer = self.dest / 'usr/local/libexec/sonoscdplayer-shutdown-display'
        self.renderer.parent.mkdir(parents=True)
        self.renderer.write_text('#!/bin/sh\nexit 0\n')
        self.renderer.chmod(0o755)
        boot = self.dest / 'boot/firmware'
        boot.mkdir(parents=True)
        (boot / 'config.txt').write_text('# config\n')
        config = self.base / 'player.toml'
        config.write_text('[display]\n')
        self.log = self.base / 'commands.log'
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        sudo = bin_dir / 'sudo'
        # Record rather than execute every privileged operation.
        sudo.write_text('#!/bin/sh\nprintf "SUDO %s\\n" "$*" >> "$TEST_LOG"\n')
        sudo.chmod(0o755)
        self.env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ['PATH'],
                        HOME=str(self.base), SHUTDOWN_SCREENS_ROOT=str(self.dest),
                        BOOT_DIR='/boot/firmware', DISPLAY_CONFIG=str(config),
                        PYTHON=sys.executable, SPLASH_ASSEMBLER='', TEST_LOG=str(self.log))

    def run_screen_installer(self, *args):
        return subprocess.run(['sh', str(self.tools / 'install_screens.sh'), *args],
                              env=self.env, text=True, capture_output=True)

    def test_standalone_update_rebuilds_and_installs_renderer(self):
        result = self.run_screen_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log.read_text()
        self.assertEqual(log.count('BUILT'), 1)
        self.assertIn('SUDO install -m 0755', log)

    def test_setup_reuses_renderer(self):
        result = self.run_screen_installer('--renderer-installed')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('unchanged:', result.stdout)
        self.assertFalse(self.log.exists())

    def test_display_without_screens_disables_old_programs(self):
        self.screens_supported.write_text('no')
        result = self.run_screen_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log.read_text()
        self.assertNotIn('BUILT', log)
        self.assertIn(f'SUDO chmod a-x {self.renderer}', log)
        self.assertIn('no boot splash for ssd1327 yet', result.stdout)

    def test_reuse_without_renderer_refused_before_boot_changes(self):
        self.renderer.unlink()
        result = self.run_screen_installer('--renderer-installed')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('already be installed', result.stderr)
        self.assertFalse(self.log.exists())
        self.assertFalse((self.source / 'build').exists())

    def test_setup_checks_access_before_service_install_and_uses_one_build(self):
        script = (self.root / 'scripts/setup.sh').read_text()
        self.assertLess(script.index('"${hardware[@]}" || fail'),
                        script.index('"$ROOT/tools/setup_runtime_access.py"'))
        self.assertLess(script.index('"$ROOT/tools/setup_runtime_access.py"'),
                        script.index('"${install_cmd[@]}"'))
        self.assertEqual(script.count('sh "$ROOT/tools/build_shutdown_renderer.sh"'), 1)
        self.assertIn('sh "$ROOT/tools/install_screens.sh" --renderer-installed', script)
        self.assertNotIn('/opt/sonoscdplayer-boot', script)
