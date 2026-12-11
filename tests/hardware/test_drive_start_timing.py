"""Drive start timing: the arithmetic, one cycle with fakes, and the tool."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

from sonoscdplayer.audio.table_of_contents import PCM_BYTES_PER_SECOND
from sonoscdplayer.drive import start_timing as timing

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import measure_drive_start as tool  # noqa: E402

TOC_OUTPUT = """
Table of contents (audio tracks only):
track        length               begin        copy pre ch
===========================================================
  1.    15000 [03:20.00]        0 [00:00.00]    no   no  2
  2.    12000 [02:40.00]    15000 [03:20.00]    no   no  2
TOTAL   27000 [06:00.00]    (audio only)
"""


class ArithmeticTests(unittest.TestCase):
    def test_needed_buffer_is_the_largest_lag(self):
        # Nothing for 6 s, then reading at 2x.
        arrivals = [(6.0, 0.5), (7.0, 2.5), (8.0, 4.5), (12.0, 12.5)]
        self.assertAlmostEqual(timing.needed_buffer(arrivals), 6.0)
        # Slow at first: the lag grows after the first audio.
        arrivals = [(2.0, 0.5), (6.0, 1.0), (8.0, 9.0)]
        self.assertAlmostEqual(timing.needed_buffer(arrivals), 5.0)
        self.assertEqual(timing.needed_buffer([]), 0.0)

    def test_read_speed(self):
        self.assertAlmostEqual(timing.read_speed([(5.0, 1.0), (15.0, 31.0)]), 3.0)
        self.assertIsNone(timing.read_speed([(5.0, 1.0)]))

    def test_span(self):
        self.assertEqual(timing.span(3, 0), '3')
        self.assertEqual(timing.span(3, 75), '3[1:15.00]-3')

    def test_choose_track(self):
        toc = timing.parse_cdparanoia_query(TOC_OUTPUT)
        self.assertEqual(timing.choose_track(toc, 'first'), 1)
        self.assertEqual(timing.choose_track(toc, 'last'), 2)
        self.assertEqual(timing.choose_track(toc, '2'), 2)
        with self.assertRaises(ValueError):
            timing.choose_track(toc, '9')


class FakeDrive:
    """sg_start, cdparanoia -Q and a streaming cdparanoia on a fake clock."""

    def __init__(self, *, wake=3.0, first_audio=4.0, speed=2.0, fail=None):
        self.now = 0.0
        self.calls = []
        self.wake, self.first_audio, self.speed, self.fail = wake, first_audio, speed, fail
        self.stream_started = None

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def run(self, command, **_kwargs):
        self.calls.append(command[:2])
        if self.fail == command[1]:
            return SimpleNamespace(returncode=1, stdout='', stderr='')
        if command[:2] == ['sg_start', '--start']:
            self.now += self.wake
        if command[-1] == '-Q':
            self.now += 0.5
            return SimpleNamespace(returncode=0, stdout='', stderr=TOC_OUTPUT)
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def popen(self, command, **_kwargs):
        self.calls.append(command[:2] + [command[-2]])
        self.stream_started = self.now
        drive = self

        class Process:
            stdout = SimpleNamespace(fileno=lambda: 7)
            killed = False

            def kill(self):
                Process.killed = True

            def wait(self):
                return 0
        self.process = Process
        return Process()

    def read(self, _descriptor, size):
        if self.now < self.stream_started + self.first_audio:
            self.now = self.stream_started + self.first_audio
        self.now += size / PCM_BYTES_PER_SECOND / self.speed
        return b'\0' * size


class CycleTests(unittest.TestCase):
    def timer(self, drive):
        return timing.StartTimer('/dev/sr0', run=drive.run, popen=drive.popen,
                                 clock=drive.clock, sleep=drive.sleep, read=drive.read)

    def test_standby_cycle_measures_like_the_player(self):
        drive = FakeDrive(wake=3.0, first_audio=4.0, speed=2.0)
        steps = []
        cycle = self.timer(drive).cycle(1, idle_seconds=25, audio_seconds=20,
                                        progress=steps.append)
        self.assertIsNone(cycle.error)
        self.assertEqual(drive.calls, [['sg_start', '--stop'], ['sg_start', '--start'],
                                       ['cdparanoia', '-d'], ['cdparanoia', '-q', '1']])
        self.assertEqual(len(steps), 3)                      # idle in 10 s steps
        self.assertAlmostEqual(cycle.start_command, 3.0)
        self.assertAlmostEqual(cycle.table_of_contents, 3.5)
        self.assertAlmostEqual(cycle.first_audio, 7.5 + 65536 / PCM_BYTES_PER_SECOND / 2, places=2)
        self.assertAlmostEqual(cycle.read_speed, 2.0, places=1)
        self.assertGreaterEqual(cycle.audio_seconds, 20)
        # At 2x the drive only falls further behind before the first audio.
        self.assertAlmostEqual(cycle.needed_buffer, cycle.first_audio)
        self.assertTrue(drive.process.killed)

    def test_spinning_cycle_skips_the_spin_down(self):
        drive = FakeDrive(wake=0.1, first_audio=0.3)
        cycle = self.timer(drive).cycle(2, idle_seconds=0, audio_seconds=10, spin_down=False)
        self.assertEqual(cycle.label, 'spinning')
        self.assertNotIn(['sg_start', '--stop'], drive.calls)

    def test_failure_is_recorded(self):
        drive = FakeDrive(fail='--start')
        cycle = self.timer(drive).cycle(1, idle_seconds=5, audio_seconds=10)
        self.assertIn('exited with code 1', cycle.error)
        self.assertIsNone(cycle.needed_buffer)

    def test_report(self):
        report = timing.TimingReport('0.9.0', 'VENDOR MODEL', 1, 0)
        drive = FakeDrive()
        report.cycles.append(self.timer(drive).cycle(1, idle_seconds=5, audio_seconds=20))
        report.cycles.append(timing.Cycle('standby', 5.0, error='RuntimeError: x'))
        summary = report.summary()
        self.assertEqual(summary['cycles'], 1)
        text = timing.format_report(report)
        self.assertIn('start buffer needs at least', text)
        self.assertIn('failed: RuntimeError: x', text)
        data = json.loads(json.dumps(report.as_dict()))
        self.assertEqual(len(data['cycles']), 2)
        self.assertIsNone(timing.TimingReport('0.9.0', 'x', 1, 0).summary())


class ToolTests(unittest.TestCase):
    @staticmethod
    @contextmanager
    def lock(_device, blocking):
        yield True

    def run_tool(self, argv, *, player_running=False, drive=None):
        drive = drive or FakeDrive()

        def run_command(command, **kwargs):
            if command[:2] == ['systemctl', 'is-active']:
                return SimpleNamespace(returncode=0 if player_running else 3)
            return drive.run(command, **kwargs)

        def factory(device, run):
            return timing.StartTimer(device, run=run, popen=drive.popen, clock=drive.clock,
                                     sleep=drive.sleep, read=drive.read)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = tool.main(argv, run_command=run_command, find_devices=lambda: ['/dev/sr0'],
                             timer_factory=factory, lock=self.lock)
        return code, out.getvalue(), err.getvalue()

    def test_refuses_while_the_player_runs(self):
        code, _, err = self.run_tool([], player_running=True)
        self.assertEqual(code, tool.COULD_NOT_RUN)
        self.assertIn('systemctl stop', err)

    def test_measures_cycles_plus_one_spinning(self):
        code, out, _ = self.run_tool(['--cycles', '2', '--idle', '5', '--audio', '10', '--json'])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual([c['label'] for c in data['cycles']], ['standby', 'standby', 'spinning'])
        self.assertEqual(data['summary']['cycles'], 2)
        self.assertNotIn('/dev/sr0', json.dumps(data['summary']))

    def test_bounds_are_checked(self):
        for argv in (['--cycles', '0'], ['--idle', '1'], ['--audio', '500']):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                tool.parse_arguments(argv)


if __name__ == '__main__':
    unittest.main()
