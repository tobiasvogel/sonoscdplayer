"""Headless checks for the installation helpers (no system changes)."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('install_runtime_services', ROOT / 'tools/install_runtime_services.py')
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


class RuntimeServiceInstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.rendered = self.base / 'rendered'
        self.rendered.mkdir()
        self.units = self.base / 'units'
        self.polkit = self.base / 'polkit'
        for name in mod.UNITS[:4]:
            (self.rendered / name).write_text('[Unit]\nDescription=Test\n')
        self.target = self.base / mod.SYSTEMD_TARGET_UNIT
        self.target.write_text('[Unit]\nDescription=Target\n')

    def test_plan_does_not_write_and_includes_target(self):
        files = mod.plan(self.rendered, self.units, self.polkit, target_unit=self.target)
        self.assertEqual(len(files), 5)
        self.assertFalse(self.units.exists())

    def test_refuse_modified_existing_unit(self):
        self.units.mkdir()
        (self.units / mod.UNITS[0]).write_text('Something else')
        with self.assertRaisesRegex(ValueError, 'differs'):
            mod.plan(self.rendered, self.units, self.polkit, target_unit=self.target)

    def test_refuse_dropins(self):
        path = self.units / (mod.UNITS[0] + '.d')
        path.mkdir(parents=True)
        (path / 'override.conf').write_text('anything')
        with self.assertRaisesRegex(ValueError, 'drop-ins'):
            mod.plan(self.rendered, self.units, self.polkit, target_unit=self.target)

    def test_refuse_unrendered_placeholder(self):
        (self.rendered / mod.UNITS[0]).write_text('@SONOSCDPLAYER_USER@')
        with self.assertRaisesRegex(ValueError, 'placeholder'):
            mod.plan(self.rendered, self.units, self.polkit, target_unit=self.target)

    def test_explicit_opt_in_sensor_and_early_led(self):
        sensor = self.base / mod.SENSOR
        sensor.write_text('[Unit]\nDescription=Sensor\n')
        (self.rendered / mod.UNITS[4]).write_text('[Unit]\nDescription=LED\n')
        files = mod.plan(self.rendered, self.units, self.polkit, sensor_unit=sensor,
                         target_unit=self.target, early_led=True)
        self.assertEqual(len(files), 7)

    def test_missing_requested_early_led_refused(self):
        with self.assertRaisesRegex(ValueError, 'Missing required rendered unit'):
            mod.plan(self.rendered, self.units, self.polkit,
                     target_unit=self.target, early_led=True)

    def test_optional_shutdown_units_added_only_when_requested(self):
        shutdown_dir = self.base / 'shutdown'
        shutdown_dir.mkdir()
        for name in mod.SHUTDOWN_UNITS:
            (shutdown_dir / name).write_text('[Unit]\nDescription=Shutdown test\n')
        ordinary = mod.plan(self.rendered, self.units, self.polkit,
                            target_unit=self.target)
        selected = mod.plan(self.rendered, self.units, self.polkit,
                            target_unit=self.target, shutdown_units_dir=shutdown_dir)
        self.assertEqual(len(selected), len(ordinary) + 2)
        self.assertEqual({target.name for _, target in selected} -
                         {target.name for _, target in ordinary}, set(mod.SHUTDOWN_UNITS))

    def test_missing_optional_shutdown_unit_fails_closed(self):
        shutdown_dir = self.base / 'shutdown'
        shutdown_dir.mkdir()
        (shutdown_dir / mod.SHUTDOWN_UNITS[0]).write_text('test')
        with self.assertRaisesRegex(ValueError, 'Missing requested shutdown unit'):
            mod.plan(self.rendered, self.units, self.polkit,
                     target_unit=self.target, shutdown_units_dir=shutdown_dir)

    def test_preview_no_side_effects(self):
        result = subprocess.run([sys.executable, str(ROOT / 'tools/install_runtime_services.py'),
                                 '--rendered-dir', str(self.rendered), '--target-unit', str(self.target),
                                 '--unit-dir', str(self.units), '--polkit-dir', str(self.polkit)],
                                capture_output=True, text=True, check=True)
        self.assertIn('Preview only', result.stdout)
        self.assertFalse(self.units.exists())


class SetupShellTests(unittest.TestCase):
    def setUp(self):
        # An empty configuration directory, so that the result does not depend
        # on whether this machine has /etc/sonoscdplayer installed.
        config_dir = tempfile.TemporaryDirectory()
        self.addCleanup(config_dir.cleanup)
        self.env = dict(os.environ, SONOSCDPLAYER_CONFIG_DIR=config_dir.name)

    def test_syntax(self):
        subprocess.run(['bash', '-n', str(ROOT / 'scripts/setup.sh')], check=True)

    def test_no_choice_without_terminal(self):
        result = subprocess.run(['bash', str(ROOT / 'scripts/setup.sh'), '--dry-run',
                                 '--service-user', 'nobody'],
                                stdin=subprocess.DEVNULL, env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Missing --packages_opt selection', result.stderr)

    def test_start_buffer_without_services_refused(self):
        result = subprocess.run([
            'bash', str(ROOT / 'scripts/setup.sh'), '--dry-run',
            '--service-user', 'nobody',
            '--packages', 'no', '--spi', 'no', '--i2c', 'no',
            '--config', 'no', '--sensor', 'no', '--services', 'no',
            '--start-buffer', 'yes', '--screens', 'no', '--color', 'never'],
            stdin=subprocess.DEVNULL, env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('conflicts with option BUFFER', result.stderr)

    def test_start_buffer_is_asked_and_written_with_the_services(self):
        script = (ROOT / 'scripts/setup.sh').read_text(encoding='utf-8')
        self.assertIn("ask_yes_no BUFFER 'Read the start of the selected track", script)
        self.assertIn('update_installation.py" --start-buffer "$BUFFER"', script)

    def test_sensor_without_services_refused_before_install(self):
        result = subprocess.run([
            'bash', str(ROOT / 'scripts/setup.sh'), '--dry-run',
            '--service-user', 'nobody',
            '--packages', 'no', '--spi', 'no', '--i2c', 'no',
            '--config', 'no', '--sensor', 'yes', '--services', 'no',
            '--screens', 'no', '--color', 'never'],
            stdin=subprocess.DEVNULL, env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('requires --services yes', result.stderr)

    def test_noninteractive_screens_requires_splash_choice(self):
        cmd = ['bash', str(ROOT / 'scripts/setup.sh'), '--dry-run',
               '--service-user', 'nobody',
               '--packages', 'no', '--spi', 'no', '--i2c', 'no',
               '--config', 'no', '--sensor', 'no', '--services', 'no',
               '--screens', 'yes', '--color', 'never']
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, env=self.env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Missing --assembler selection', result.stderr)

    def test_shutdown_service_option_needs_screen_choice(self):
        cmd = ['bash', str(ROOT / 'scripts/setup.sh'), '--dry-run',
               '--service-user', 'nobody',
               '--packages', 'no', '--spi', 'no', '--i2c', 'no',
               '--config', 'no', '--sensor', 'no', '--services', 'no',
               '--screens', 'no', '--shutdown-services', 'yes', '--color', 'never']
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, env=self.env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('require --screens yes', result.stderr)

    def test_incomplete_screens_preview_reports_missing_prerequisites(self):
        cmd = ['bash', str(ROOT / 'scripts/setup.sh'), '--dry-run',
               '--service-user', 'nobody',
               '--packages', 'no', '--spi', 'no', '--i2c', 'no',
               '--config', 'no', '--sensor', 'no', '--services', 'no',
               '--screens', 'yes', '--splash-assembler', 'yes', '--color', 'never']
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, env=self.env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Missing required configuration', result.stderr)

    def test_fully_specified_preview(self):
        # Exercise the real shell orchestration, independently of the host's
        # /opt ownership and installed units. The
        # actual preflight and deployment helpers have their own unit tests.
        import shutil
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'software source'
            (source / 'scripts').mkdir(parents=True)
            (source / 'tools').mkdir()
            script = source / 'scripts/setup.sh'
            shutil.copyfile(ROOT / 'scripts/setup.sh', script)
            (source / 'tools/setup_preflight.py').write_text(
                "import sys\n"
                "assert sys.argv[sys.argv.index('--mode') + 1] == 'preview'\n"
                "assert sys.argv[sys.argv.index('--venv') + 1] == '/opt/sonoscdplayer/.venv'\n"
                "print('TEST: preflight preview')\n", encoding='utf-8')
            installer = source / 'tools/install_program.py'
            installer.write_text(
                "import sys\n"
                "from pathlib import Path\n"
                "assert sys.argv[1:] == ['--source', str(Path(__file__).resolve().parents[1])]\n"
                "print('TEST: program preview')\n", encoding='utf-8')
            command = ['bash', str(script), '--dry-run', '--service-user', 'nobody',
                       '--packages', 'no', '--spi', 'no', '--i2c', 'no',
                       '--config', 'no', '--sensor', 'no', '--services', 'no',
                       '--screens', 'no', '--color', 'never']
            before = {p.relative_to(source): p.read_bytes()
                      for p in source.rglob('*') if p.is_file()}
            result = subprocess.run(command, stdin=subprocess.DEVNULL,
                                    env=self.env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('TEST: preflight preview', result.stdout)
            self.assertIn('TEST: program preview', result.stdout)
            self.assertIn('Preview only', result.stdout)
            self.assertNotIn('\x1b[', result.stdout)
            self.assertEqual(before, {p.relative_to(source): p.read_bytes()
                                      for p in source.rglob('*') if p.is_file()})

            # Isolation must not hide a genuine deployment preflight failure.
            installer.write_text("raise SystemExit(1)\n", encoding='utf-8')
            result = subprocess.run(command, stdin=subprocess.DEVNULL,
                                    env=self.env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Program installation preflight failed', result.stderr)
            self.assertNotIn('Preview only', result.stdout)


if __name__ == '__main__':
    unittest.main()


class SetupPreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / 'repo'
        for name in ('scripts', 'src', 'config'):
            (self.repo / name).mkdir(parents=True)
        (self.repo / 'scripts/packages.lst').write_text('git\n')
        (self.repo / 'src/sonoscdplayer/player').mkdir(parents=True)
        (self.repo / 'src/sonoscdplayer/player/service.py').write_text('')
        self.os_release = self.base / 'os-release'
        self.os_release.write_text('ID=debian\n')
        self.pi_model = self.base / 'model'
        self.pi_model.write_bytes(b'Raspberry Pi 4 Model B\x00')
        import importlib.util
        spec = importlib.util.spec_from_file_location('setup_preflight',
                                                     ROOT / 'tools/setup_preflight.py')
        self.preflight = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.preflight)

    def args(self, **overrides):
        from argparse import Namespace
        values = dict(repo=self.repo, service_user='nobody', venv=self.base / '.venv',
                      mode='preview', packages=False, spi=False, i2c=False,
                      config=False, sensor=False, services=False, screens=False,
                      assembler=False, early_led=False, shutdown_services=False,
                      power_actions=False, drive_activity_events=False,
                      connect_gestures=False, network_setup=False)
        values.update(overrides)
        return Namespace(**values)

    def test_preview_on_other_hardware_warns_not_fails(self):
        self.pi_model.write_text('Generic VM')
        errors, warnings = self.preflight.check(
            self.args(), pi_model=self.pi_model, os_release=self.os_release)
        self.assertEqual(errors, [])
        self.assertTrue(any('Raspberry Pi' in item for item in warnings))

    def test_apply_on_other_hardware_fails_closed(self):
        from unittest.mock import patch
        self.pi_model.write_text('Generic VM')
        with patch.object(self.preflight.os, 'geteuid', return_value=0):
            errors, _ = self.preflight.check(
                self.args(mode='apply'), pi_model=self.pi_model,
                os_release=self.os_release)
        self.assertTrue(any('Raspberry Pi' in item for item in errors))

    def test_config_template_validation_before_install(self):
        errors = []
        for name in self.preflight.CONFIG_NAMES:
            (self.repo / 'config' / name.replace('.toml', '.example.toml')).write_text('[broken\n')
        self.preflight.inspect_configs(self.repo, self.base / 'etc', True, True, errors)
        self.assertEqual(len(errors), 3)
        self.assertFalse((self.base / 'etc').exists())

    def test_missing_config_caught_before_install(self):
        errors = []
        self.preflight.inspect_configs(self.repo, self.base / 'etc', False, True, errors)
        self.assertEqual(len(errors), 2)
        self.assertTrue(all('Missing required' in error for error in errors))

    def test_symlink_config_refused(self):
        cfg = self.base / 'etc'
        cfg.mkdir()
        (cfg / 'player.toml').symlink_to(self.repo / 'scripts/packages.lst')
        errors = []
        self.preflight.inspect_configs(self.repo, cfg, False, False, errors)
        self.assertTrue(any('symlink' in item for item in errors))

    def test_apply_confirmation_not_valid_in_preview(self):
        command = ['bash', str(ROOT / 'scripts/setup.sh'), '--dry-run',
                   '--yes', '--service-user', 'nobody',
                   '--packages', 'no',
                   '--spi', 'no', '--i2c', 'no', '--config', 'no',
                   '--sensor', 'no', '--services', 'no', '--screens', 'no',
                   '--color', 'never']
        result = subprocess.run(command, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--yes requires --apply', result.stderr)
