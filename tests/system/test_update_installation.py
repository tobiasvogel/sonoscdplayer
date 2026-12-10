"""Update of services and rules: read installed components, add and replace only."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools import install_runtime_services as installer
from tools import render_runtime_units as renderer
from tools import update_installation as update

ROOT = Path(__file__).resolve().parents[2]


class UpdateInstallationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.units, self.polkit = base / 'units', base / 'polkit'
        self.avahi, self.hooks = base / 'avahi', base / 'hooks'
        for directory in (self.units, self.polkit, self.hooks):
            directory.mkdir()
        env = mock.patch.dict(os.environ, {'SONOSCDPLAYER_CONFIG_DIR': '/etc/example'})
        env.start()
        self.addCleanup(env.stop)
        self.install = Path('/opt/sonoscdplayer')
        # An installation as setup made it: web client, POWER, no WLAN setup.
        self.rendered = renderer.render(ROOT / 'systemd', checkout=self.install / 'src',
                                        python_venv=self.install / '.venv/bin/python',
                                        user='player', power_actions=True,
                                        drive_activity_events=True, connect_gestures=False,
                                        network_setup=False)
        for name in (*installer.UNITS[:4], installer.WEB):
            (self.units / name).write_text(self.rendered[name])
        (self.polkit / renderer.POLKIT_RULE).write_text(self.rendered[renderer.POLKIT_RULE])
        (self.units / installer.TARGET).write_bytes((ROOT / 'systemd' / installer.TARGET).read_bytes())

    def files(self):
        options = update.installed_options(self.units)
        return options, update.desired_files(ROOT, self.install, options, unit_dir=self.units,
                                             polkit_dir=self.polkit, avahi_dir=self.avahi,
                                             hook_dir=self.hooks)

    def test_options_are_read_from_installed_units(self):
        options, _ = self.files()
        self.assertEqual(options['user'], 'player')
        self.assertTrue(options['power_actions'] and options['drive_activity_events'])
        self.assertFalse(options['connect_gestures'] or options['network_setup'])
        self.assertTrue(options['web'])
        self.assertFalse(options['early_led'] or options['sensor'] or options['shutdown_units'])

    def test_new_files_of_installed_components_are_added_nothing_else(self):
        _, files = self.files()
        result = update.plan(files)
        new = {target.name for _, target, _ in result['new']}
        # Added with the installed web client and always-rendered rules.
        self.assertEqual(new, {installer.PORT80, 'sonoscdplayer-display-backup@.service',
                               '50-sonoscdplayer-display.rules', '50-sonoscdplayer-recovery.rules'})
        self.assertEqual(result['changed'], [])
        self.assertNotIn(renderer.NETWORK_RULE, {t.name for _, t, _ in files})  # option off

    def test_changed_unit_is_replaced_and_dropins_are_reported(self):
        player = self.units / installer.UNITS[0]
        player.write_text(player.read_text().replace('Restart=on-failure', 'Restart=no'))
        dropins = self.units / (installer.UNITS[0] + '.d')
        dropins.mkdir()
        (dropins / 'local.conf').write_text('[Service]\n')
        _, files = self.files()
        result = update.plan(files)
        self.assertEqual([t for _, t, _ in result['changed']], [player])
        self.assertEqual(result['dropins'], [dropins])

    def test_apply_writes_changes_and_enables_new_web_units(self):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            return mock.Mock(returncode=0)
        args = ['--unit-dir', str(self.units), '--polkit-dir', str(self.polkit),
                '--avahi-dir', str(self.avahi), '--hook-dir', str(self.hooks), '--apply']
        with mock.patch.object(update.os, 'geteuid', return_value=0), \
                mock.patch('sys.stdout'):
            self.assertEqual(update.main(args, run=run), 0)
        self.assertTrue((self.units / installer.PORT80).is_file())
        self.assertTrue((self.polkit / '50-sonoscdplayer-recovery.rules').is_file())
        self.assertIn(['systemctl', 'daemon-reload'], calls)
        self.assertIn(['systemctl', 'enable', installer.PORT80], calls)
        # A second run finds nothing to do.
        calls.clear()
        with mock.patch.object(update.os, 'geteuid', return_value=0), \
                mock.patch('sys.stdout'):
            update.main(args, run=run)
        self.assertNotIn(['systemctl', 'daemon-reload'], calls)

    def test_script_shutdown_hook_is_updated_but_compiled_hook_is_left(self):
        hook = self.hooks / update.SHUTDOWN_HOOK
        hook.write_bytes(b'#!/bin/sh\nold\n')
        _, files = self.files()
        self.assertIn(hook, {t for _, t, _ in update.plan(files)['changed']})
        hook.write_bytes(b'\x7fELF compiled')
        _, files = self.files()
        self.assertNotIn(hook, {t for _, t, _ in files})

    def test_no_installation_is_refused(self):
        (self.units / installer.UNITS[0]).unlink()
        with self.assertRaisesRegex(ValueError, 'run setup first'):
            update.installed_options(self.units)


class UpdateScriptTests(unittest.TestCase):
    def test_script_needs_root_and_offers_dry_run(self):
        script = (ROOT / 'scripts/update.sh').read_text(encoding='utf-8')
        self.assertIn('--dry-run', script)
        self.assertIn('install_program.py" --source "$ROOT" --update --apply', script)
        self.assertIn('exec bash "$INSTALL_ROOT/scripts/update.sh" --after-copy', script)


if __name__ == '__main__':
    unittest.main()
