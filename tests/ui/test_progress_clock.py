"""The display counts the playback time on between two position reads."""
import unittest

from sonoscdplayer.ui.progress_clock import MAX_COUNT_SECONDS, ProgressClock


def state(elapsed, sampled, *, mode='PLAYING', owned=True, duration=200, track=1):
    return {'player': {'mode': mode, 'track': track}, 'sonos': {'owned': owned},
            'progress': {'elapsed_seconds': elapsed, 'duration_seconds': duration,
                         'sampled_monotonic': sampled}}


def shown(clock, value, now):
    return clock.apply(value, now)['progress']['elapsed_seconds']


class ProgressClockTests(unittest.TestCase):
    def setUp(self):
        self.clock = ProgressClock()

    def test_counts_once_per_second_from_the_reading(self):
        reading = state(40, 100.0)
        self.assertEqual([shown(self.clock, reading, 100.0 + t) for t in (0, 0.4, 0.99, 1.0, 1.7, 2.0)],
                         [40, 40, 40, 41, 41, 42])

    def test_smooth_across_readings_every_two_seconds(self):
        seconds = []
        for tick in range(0, 21):           # display every 0.5 s for 10 s
            now = 100.0 + tick * 0.5
            read_at = 100.0 + 2.0 * int((now - 100.0) // 2.0)
            seconds.append(shown(self.clock, state(40 + int(read_at - 100.0), read_at), now))
        steps = {b - a for a, b in zip(seconds, seconds[1:])}
        self.assertEqual(steps, {0, 1})     # never jumps, never goes back
        self.assertEqual(seconds[-1], 50)

    def test_stops_after_a_few_seconds_without_a_new_reading(self):
        reading = state(40, 100.0)
        self.assertEqual(shown(self.clock, reading, 100.0 + MAX_COUNT_SECONDS + 5),
                         40 + MAX_COUNT_SECONDS)
        self.assertEqual(shown(self.clock, reading, 130.0), 40)   # reading too old

    def test_never_past_the_track_length(self):
        self.assertEqual(shown(self.clock, state(199, 100.0, duration=200), 103.0), 200)

    def test_corrected_duration_also_limits_the_smoothed_value(self):
        self.assertEqual(shown(self.clock, state(99, 100.0), 101.0), 100)
        self.assertEqual(shown(self.clock, state(99, 101.0, duration=99), 101.0), 99)

    def test_no_step_back_by_one_second(self):
        self.assertEqual(shown(self.clock, state(40, 100.0), 102.9), 42)
        # The new reading lags slightly behind what was counted.
        self.assertEqual(shown(self.clock, state(41, 102.95), 103.0), 42)
        self.assertEqual(shown(self.clock, state(41, 102.95), 104.0), 42)
        self.assertEqual(shown(self.clock, state(41, 102.95), 105.0), 43)

    def test_seek_back_and_new_track_are_shown_at_once(self):
        shown(self.clock, state(120, 100.0), 101.0)
        self.assertEqual(shown(self.clock, state(10, 102.0), 102.0), 10)
        shown(self.clock, state(150, 110.0, track=1), 111.0)
        self.assertEqual(shown(self.clock, state(0, 112.0, track=2), 112.0), 0)

    def test_paused_foreign_or_unknown_is_shown_as_read(self):
        for value in (state(40, 100.0, mode='PAUSED'), state(40, 100.0, owned=False),
                      state(40, None), {'player': {'mode': 'PLAYING'}}, None):
            with self.subTest(value=value):
                self.assertIs(self.clock.apply(value, 102.0), value)

    def test_input_is_not_changed(self):
        reading = state(40, 100.0)
        result = self.clock.apply(reading, 102.0)
        self.assertEqual(reading['progress']['elapsed_seconds'], 40)
        self.assertEqual(result['progress']['elapsed_seconds'], 42)


if __name__ == '__main__':
    unittest.main()
