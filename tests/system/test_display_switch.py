"""Display switch, keep and restore on temporary files; no systemd or screen build."""
from pathlib import Path
import os
import re
import subprocess
import tempfile
import unittest
from unittest import mock

from tools import display_switch as ds

OLD = b'[display]\ncontroller = "ssd1327"\ndc_pin = 25\nrst_pin = 24\n\n[audio]\nbuffer = 1\n'
NEW = b'[display]\ncontroller = "ssd1351"\ndc_pin = 25\nrst_pin = 24\n\n[audio]\nbuffer = 1\n'


class DisplaySwitchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.player = Path(directory.name) / 'player.toml'
        self.player.write_bytes(OLD)
        self.player.chmod(0o640)
        self.backup = ds.backup_path(self.player)
        self.rebuilt = []
        self.lines = []
        self.marker = Path(directory.name) / 'display-switch'
        patcher = mock.patch.object(ds, 'DISPLAY_SWITCH_MARKER', self.marker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def rebuild(self, path):
        self.rebuilt.append(Path(path).read_bytes())

    def switch(self, **kwargs):
        options = dict(confirm=lambda: True, busy=lambda: None, rebuild=self.rebuild,
                       out=self.lines.append)
        options.update(kwargs)
        return ds.switch(self.player, NEW, **options)

    def test_switch_saves_backup_writes_new_and_rebuilds(self):
        self.assertEqual(self.switch(), 0)
        self.assertEqual(self.player.read_bytes(), NEW)
        self.assertEqual(self.backup.read_bytes(), OLD)
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.rebuilt, [NEW])
        self.assertTrue(any('poweroff' in line for line in self.lines))

    def test_switch_refuses_open_backup_busy_player_and_unsupported_display(self):
        self.backup.write_bytes(OLD)
        with self.assertRaisesRegex(ds.SwitchError, 'still open'):
            self.switch()
        self.backup.unlink()
        with self.assertRaisesRegex(ds.SwitchError, 'stop playback'):
            self.switch(busy=lambda: 'player is PLAYING')
        with self.assertRaisesRegex(ds.SwitchError, 'invalid display configuration'):
            ds.switch(self.player, NEW.replace(b'ssd1351', b'sh1107'), confirm=lambda: True,
                      busy=lambda: None, rebuild=self.rebuild)
        with self.assertRaisesRegex(ds.SwitchError, 'unchanged'):
            ds.switch(self.player, OLD, confirm=lambda: True, busy=lambda: None,
                      rebuild=self.rebuild)
        self.assertEqual(self.player.read_bytes(), OLD)
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.rebuilt, [])

    def test_switch_marks_the_next_shutdown_and_restore_or_keep_clear_it(self):
        self.switch()
        self.assertTrue(self.marker.is_file())
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o644)
        ds.restore(self.player, busy=lambda: None, rebuild=self.rebuild, out=self.lines.append)
        self.assertFalse(self.marker.exists())
        self.switch()
        ds.keep(self.player, out=self.lines.append)
        self.assertFalse(self.marker.exists())

    def test_marker_only_after_a_successful_switch(self):
        self.switch(confirm=lambda: False)
        self.assertFalse(self.marker.exists())

        def broken(_path):
            raise ds.SwitchError('build failed')
        with self.assertRaises(ds.SwitchError):
            self.switch(rebuild=broken)
        self.assertFalse(self.marker.exists())

    def test_unwritable_marker_does_not_fail_the_switch(self):
        self.switch(marker=self.marker.parent / 'missing' / 'marker')
        self.assertEqual(self.player.read_bytes(), NEW)
        self.assertTrue(any('normal screen' in line for line in self.lines))

    def test_cancelled_switch_changes_nothing(self):
        self.assertEqual(self.switch(confirm=lambda: False), 1)
        self.assertEqual(self.player.read_bytes(), OLD)
        self.assertFalse(self.backup.exists())

    def test_failed_rebuild_restores_previous_configuration(self):
        def rebuild(path):
            self.rebuilt.append(Path(path).read_bytes())
            if len(self.rebuilt) == 1:
                raise ds.SwitchError('build failed')
        with self.assertRaisesRegex(ds.SwitchError, 'previous display configuration restored'):
            self.switch(rebuild=rebuild)
        self.assertEqual(self.player.read_bytes(), OLD)
        self.assertEqual(self.rebuilt, [NEW, OLD])
        self.assertFalse(self.backup.exists())

    def test_restore_puts_backup_back_and_deletes_it(self):
        self.switch()
        self.rebuilt.clear()
        self.assertEqual(ds.restore(self.player, busy=lambda: None, rebuild=self.rebuild,
                                    out=self.lines.append), 0)
        self.assertEqual(self.player.read_bytes(), OLD)
        self.assertEqual(self.rebuilt, [OLD])
        self.assertFalse(self.backup.exists())

    def test_restore_keeps_backup_when_rebuild_fails_and_refuses_while_busy(self):
        self.switch()
        with self.assertRaisesRegex(ds.SwitchError, 'stop playback'):
            ds.restore(self.player, busy=lambda: 'player is PLAYING', rebuild=self.rebuild)
        self.assertEqual(self.player.read_bytes(), NEW)

        def broken(_path):
            raise ds.SwitchError('build failed')
        with self.assertRaises(ds.SwitchError):
            ds.restore(self.player, busy=lambda: None, rebuild=broken)
        self.assertEqual(self.player.read_bytes(), OLD)
        self.assertTrue(self.backup.exists())  # a retry is possible

    def test_keep_deletes_backup_and_requires_one(self):
        with self.assertRaisesRegex(ds.SwitchError, 'no saved'):
            ds.keep(self.player, out=self.lines.append)
        self.switch()
        ds.keep(self.player, out=self.lines.append)
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.player.read_bytes(), NEW)

    def test_invalid_backup_is_not_restored(self):
        self.backup.write_bytes(b'[display]\ncontroller = 7\n')
        with self.assertRaisesRegex(ds.SwitchError, 'invalid display configuration'):
            ds.restore(self.player, busy=lambda: None, rebuild=self.rebuild)
        self.assertEqual(self.player.read_bytes(), OLD)

    def test_rebuild_uses_screen_installer_with_config_and_assembler(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assembler = root / 'build/raspberrypi-utils-abc/splashasm/splash_assembler.py'
            assembler.parent.mkdir(parents=True)
            assembler.touch()
            calls = []

            def run(cmd, **kwargs):
                calls.append((cmd, kwargs['env']))
                return subprocess.CompletedProcess(cmd, 0)
            ds.rebuild_screens(self.player, root=root, run=run)
            cmd, env = calls[0]
            self.assertEqual(cmd, ['sh', str(root / 'tools/install_screens.sh')])
            self.assertEqual(env['DISPLAY_CONFIG'], str(self.player))
            self.assertEqual(env['SPLASH_ASSEMBLER'], str(assembler))
            with self.assertRaises(ds.SwitchError):
                ds.rebuild_screens(self.player, root=root,
                                   run=lambda cmd, **_: subprocess.CompletedProcess(cmd, 3))

    def test_web_restore_powers_off_only_after_success(self):
        calls = []
        run = lambda cmd, **_: calls.append(cmd)  # noqa: E731
        with mock.patch.object(ds.os, 'geteuid', return_value=0), \
                mock.patch.object(ds, 'restore', return_value=0) as restore:
            self.assertEqual(ds.main(['--web-request', 'restore', '--config', str(self.player)],
                                     run=run), 0)
            restore.assert_called_once_with(self.player)
            self.assertEqual(calls, [['systemctl', '--no-block', 'poweroff']])
            calls.clear()
            restore.side_effect = ds.SwitchError('build failed')
            self.assertEqual(ds.main(['--web-request', 'restore', '--config', str(self.player)],
                                     run=run), 1)
            self.assertEqual(calls, [])
            self.assertEqual(ds.main(['--restore', '--config', str(self.player)], run=run), 1)
            self.assertEqual(calls, [])

    def test_web_keep_never_powers_off(self):
        calls = []
        self.backup.write_bytes(OLD)
        with mock.patch.object(ds.os, 'geteuid', return_value=0):
            self.assertEqual(ds.main(['--web-request', 'keep', '--config', str(self.player)],
                                     run=lambda cmd, **_: calls.append(cmd)), 0)
        self.assertEqual(calls, [])
        self.assertFalse(self.backup.exists())

if __name__ == '__main__':
    unittest.main()


class DisplayBackupUnitTests(unittest.TestCase):
    def test_rendered_unit_and_rule_grant_only_the_two_fixed_instances(self):
        from tools.render_runtime_units import DISPLAY_RULE, DISPLAY_UNIT, render
        root = Path(__file__).resolve().parents[2]
        with mock.patch.dict(os.environ, {'SONOSCDPLAYER_CONFIG_DIR': '/etc/example'}):
            units = render(root / 'systemd', checkout='/opt/example/src',
                           python_venv='/opt/example/.venv/bin/python', user='player')
        unit, rule = units[DISPLAY_UNIT], units[DISPLAY_RULE]
        self.assertIn('ExecStart=/opt/example/.venv/bin/python -I -B '
                      '/opt/example/tools/display_switch.py --web-request %i', unit)
        self.assertIn('Type=oneshot', unit)
        self.assertNotIn('[Install]', unit)  # never enabled
        self.assertNotIn('User=', unit)      # root helper
        self.assertIn('subject.user === "player"', rule)
        self.assertIn('action.lookup("verb") === "start"', rule)
        self.assertEqual(sorted(set(re.findall(r'"(sonoscdplayer-[^"]+)"', rule))), [
            'sonoscdplayer-display-backup@keep.service',
            'sonoscdplayer-display-backup@restore.service'])



class Port80Tests(unittest.TestCase):
    def test_port80_forwarding_keeps_the_hotspot_page(self):
        from tools.render_runtime_units import PORT80_UNIT, render
        root = Path(__file__).resolve().parents[2]
        with mock.patch.dict(os.environ, {'SONOSCDPLAYER_CONFIG_DIR': '/etc/example'}):
            unit = render(root / 'systemd', checkout='/opt/example/src',
                          python_venv='/opt/example/.venv/bin/python', user='player')[PORT80_UNIT]
        self.assertIn('ExecStart=/usr/sbin/nft -f /opt/example/systemd/sonoscdplayer-port80.nft', unit)
        self.assertIn('ExecReload=/usr/sbin/nft -f /opt/example/systemd/sonoscdplayer-port80.nft', unit)
        # A missing table (flushed by someone else) must not fail the stop.
        self.assertIn('ExecStop=-/usr/sbin/nft delete table ip sonoscdplayer', unit)
        # Restarting or reloading nftables flushes the ruleset: load the table again.
        for line in ('After=nftables.service', 'PartOf=nftables.service',
                     'ReloadPropagatedFrom=nftables.service'):
            self.assertIn(line, unit)
        rules = (root / 'systemd/sonoscdplayer-port80.nft').read_text(encoding='utf-8')
        body = rules[rules.index('table ip sonoscdplayer {'):]
        # The hotspot exception comes before the redirect, and only port 80 is touched.
        self.assertLess(body.index('ip daddr 10.42.0.0/16 return'), body.index('redirect to :8081'))
        self.assertEqual(re.findall(r'dport (\d+)', body), ['80'])
        self.assertIn('table ip sonoscdplayer\ndelete table ip sonoscdplayer\n', rules)


class HostnameTests(unittest.TestCase):
    def test_setup_offers_the_device_name_with_yes(self):
        script = (Path(__file__).resolve().parents[2] / 'scripts/setup.sh').read_text(encoding='utf-8')
        self.assertIn('DEVICE_NAME=sonoscdplayer', script)
        line = next(l for l in script.splitlines() if l.startswith('ask_yes_no HOSTNAME_OPT'))
        self.assertFalse(line.rstrip().endswith(' no'))
        self.assertIn('raspi-config nonint do_hostname "$DEVICE_NAME"', script)
        self.assertIn('HOSTNAME_OPT)', script.split('OPTIONS=(', 1)[1].split('\n', 1)[0])
