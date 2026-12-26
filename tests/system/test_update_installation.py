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
        (self.units / installer.SYSTEMD_TARGET_UNIT).write_bytes((ROOT / 'systemd' / installer.SYSTEMD_TARGET_UNIT).read_bytes())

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

    def run_main(self, *extra):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            return mock.Mock(returncode=0)
        args = ['--unit-dir', str(self.units), '--polkit-dir', str(self.polkit),
                '--avahi-dir', str(self.avahi), '--hook-dir', str(self.hooks), *extra]
        with mock.patch.object(update.os, 'geteuid', return_value=0), \
                mock.patch('sys.stdout') as stdout:
            self.assertEqual(update.main(args, run=run), 0)
        printed = ''.join(call.args[0] for call in stdout.write.call_args_list)
        return calls, printed

    def test_add_sensor_installs_and_enables_its_unit(self):
        calls, printed = self.run_main('--add', 'sensor')
        self.assertIn('Adding: light sensor', printed)
        self.assertFalse((self.units / installer.SENSOR).exists())  # plan only
        calls, _ = self.run_main('--add', 'sensor', '--apply')
        self.assertEqual((self.units / installer.SENSOR).read_bytes(),
                         (ROOT / 'src/native/apds9306/service' / installer.SENSOR).read_bytes())
        self.assertIn(['systemctl', 'enable', installer.SENSOR], calls)
        self.assertTrue(update.installed_options(self.units)['sensor'])
        # Later plain updates keep it.
        calls, printed = self.run_main('--add', 'sensor')
        self.assertIn('Already installed: light sensor', printed)

    def test_add_web_to_an_installation_without_it(self):
        (self.units / installer.WEB).unlink()
        self.assertFalse(update.installed_options(self.units)['web'])
        self.avahi.mkdir()
        calls, _ = self.run_main('--add', 'web', '--apply')
        for name in (installer.WEB, installer.PORT80, 'sonoscdplayer-display-backup@.service'):
            self.assertTrue((self.units / name).is_file(), name)
        self.assertTrue((self.polkit / '50-sonoscdplayer-display.rules').is_file())
        self.assertTrue((self.avahi / installer.AVAHI_SERVICE).is_file())
        self.assertIn(['systemctl', 'enable', installer.WEB, installer.PORT80], calls)
        self.assertEqual(sum(cmd[:2] == ['systemctl', 'enable'] for cmd in calls), 1)

    def test_unknown_component_is_refused(self):
        with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
            update.main(['--add', 'printer'])
        with self.assertRaisesRegex(ValueError, 'Unknown'):
            update.add_components({'web': False}, ['printer'])

    def test_enable_ambient_changes_only_the_two_values(self):
        player = self.units.parent / 'player.toml'
        original = (ROOT / 'config/player.example.toml').read_text(encoding='utf-8')
        original = original.replace('ambient_auto = true', 'ambient_auto = false')
        original = original.replace('[led_outputs.ambient]\nenabled = true',
                                    '[led_outputs.ambient]\nenabled = false')
        player.write_text(original, encoding='utf-8')
        player.chmod(0o640)
        self.assertTrue(update.enable_ambient(player, now=0))
        import tomllib
        new = player.read_text(encoding='utf-8')
        parsed = tomllib.loads(new)
        self.assertIs(parsed['display']['ambient_auto'], True)
        self.assertIs(parsed['led_outputs']['ambient']['enabled'], True)
        changed = [(a, b) for a, b in zip(original.splitlines(), new.splitlines()) if a != b]
        self.assertEqual(len(changed), 2)
        self.assertEqual(len(original.splitlines()), len(new.splitlines()))
        self.assertEqual(player.stat().st_mode & 0o777, 0o640)
        backups = list(player.parent.glob('player.toml.bak-*'))
        self.assertEqual([b.read_text(encoding='utf-8') for b in backups], [original])
        self.assertFalse(update.enable_ambient(player, now=60))  # already on

    def test_enable_ambient_adds_missing_keys(self):
        player = self.units.parent / 'player.toml'
        player.write_text('[display]\ncontroller = "ssd1327"\n\n[led_outputs]\npower_pin = 12\n',
                          encoding='utf-8')
        self.assertTrue(update.enable_ambient(player, now=0))
        import tomllib
        parsed = tomllib.loads(player.read_text(encoding='utf-8'))
        self.assertIs(parsed['display']['ambient_auto'], True)
        self.assertIs(parsed['led_outputs']['ambient']['enabled'], True)

    def test_start_buffer_switch_keeps_the_rest(self):
        import tomllib
        player = self.units.parent / 'player.toml'
        original = (ROOT / 'config/player.example.toml').read_text(encoding='utf-8')
        player.write_text(original, encoding='utf-8')
        with mock.patch('sys.stdout'):
            self.assertEqual(update.main(['--start-buffer', 'yes', str(player)]), 0)
        new = player.read_text(encoding='utf-8')
        self.assertIs(tomllib.loads(new)['audio_startup']['start_buffer'], True)
        self.assertEqual(sum(a != b for a, b in zip(original.splitlines(), new.splitlines())), 1)
        self.assertFalse(update.set_player_values(player, {('audio_startup', 'start_buffer'): True}))
        with mock.patch('sys.stdout'):
            update.main(['--start-buffer', 'no', str(player)])
        self.assertIs(tomllib.loads(player.read_text(encoding='utf-8'))['audio_startup']['start_buffer'],
                      False)
        with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
            update.main(['--start-buffer', 'maybe', str(player)])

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

    def test_add_is_passed_on_and_validated(self):
        import subprocess
        script = (ROOT / 'scripts/update.sh').read_text(encoding='utf-8')
        self.assertIn('--after-copy --yes --color "$COLOR" "${ADD_ARGS[@]}"', script)
        self.assertIn('--apply "${ADD_ARGS[@]}"', script)
        self.assertIn('--enable-ambient', script)
        result = subprocess.run(['bash', str(ROOT / 'scripts/update.sh'), '--add', 'printer'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('web or sensor', result.stderr)


if __name__ == '__main__':
    unittest.main()
