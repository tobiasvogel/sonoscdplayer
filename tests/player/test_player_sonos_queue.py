"""The whole CD as one block in the Sonos queue: Sonos plays on by
itself, the Sonos app may skip, player and OLED follow."""
import re
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sonoscdplayer.player.controller import Controller
from sonoscdplayer.player.state import Mode, PlayerState
from sonoscdplayer.sonos.track_metadata import use_queue_from_config

from test_player_controller import FakePlayer, FakeServer

META = {'album': 'Album', 'artist': 'Artist',
        'tracks': [{'number': 1, 'title': 'One'}, {'number': 2, 'title': 'Two'},
                   {'number': 3, 'title': 'Three'}]}
FOREIGN = 'x-sonos-spotify:foreign'
URL = 'http://192.0.2.10:8765/session/{}/track/{}.wav'


def entry(uri):
    return SimpleNamespace(resources=[SimpleNamespace(uri=uri)])


class QueuePlayer(FakePlayer):
    def __init__(self, queue=(FOREIGN,), mode='NORMAL'):
        super().__init__()
        self.queue = [entry(u) for u in queue]
        self.play_mode = mode
        self.media_uri = ''
        self.direct = []
        self.didls = []
        outer = self

        self.seeks = []
        self.queue_starts = 0

        class AV:
            def GetMediaInfo(self, _args):
                return {'CurrentURI': outer.media_uri}

            def Seek(self, args):
                args = dict(args)
                assert args['Unit'] == 'TRACK_NR'
                outer.seeks.append(args['Target'])
                outer.uri = outer.queue[args['Target'] - 1].resources[0].uri
                outer.transport = 'TRANSITIONING'
        self.avTransport = AV()

    def play(self):
        self.plays.append(self.uri)

    def add_to_queue(self, didl):
        self.didls.append(didl)
        url = re.search(r'<res[^>]*>([^<]+)</res>', didl).group(1)
        self.queue.append(entry(url))
        return len(self.queue)

    def play_from_queue(self, index):
        # Like SoCo: the queue becomes the source (Sonos starts at its
        # first entry), then the seek follows.
        self.queue_starts += 1
        self.uri = self.queue[index].resources[0].uri
        self.media_uri = 'x-rincon-queue:TEST_UID#0'
        self.transport = 'TRANSITIONING'
        self.plays.append(self.uri)

    def play_uri(self, url, title='', meta=''):
        self.direct.append(url)
        super().play_uri(url, title)

    def get_queue(self, start=0, max_items=100):
        return self.queue[start:start + max_items]

    def remove_from_queue(self, index):
        del self.queue[index]

    def uris(self):
        return [e.resources[0].uri for e in self.queue]


def block(session):
    return [URL.format(session, n) for n in (1, 2, 3)]


class QueueTests(unittest.TestCase):
    def setUp(self):
        patcher = patch('sonoscdplayer.player.controller.didl_item', lambda didl: didl)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, player, metadata=META, use_queue=True, tracks=(1, 2, 3)):
        self.p, self.s = player, FakeServer()

        def verify(_uid):
            if self.p.transport != 'STOPPED':
                raise RuntimeError('not STOPPED')
            return self.p
        c = Controller(PlayerState().disc_loaded(tracks), 'TEST_UID', '192.0.2.10', 8765,
                       self.s, verify)
        c.metadata_snapshot, c.use_queue = metadata, use_queue
        self.c = c
        return c

    def playing(self):
        self.c.play()
        self.p.transport = 'PLAYING'
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.PLAYING)

    def test_whole_disc_appended_and_selected_track_started(self):
        self.make(QueuePlayer())
        self.c.state = self.c.state.select(2)
        self.playing()
        session = self.s.options['session_id']
        self.assertRegex(session, r'^[0-9a-f]{32}$')
        self.assertEqual(self.p.uris(), [FOREIGN] + block(session))
        self.assertEqual(self.p.uri, URL.format(session, 2))
        self.assertEqual(self.s.options.get('disc'), True)
        self.assertIn('<dc:title>Two</dc:title>', self.p.didls[1])
        self.assertEqual(self.p.direct, [])

    def test_start_refuses_a_replaced_destination_and_keeps_the_replacement(self):
        self.make(QueuePlayer())
        self.c.state = self.c.state.select(2)
        append = self.p.add_to_queue

        def replace_during_enqueue(didl):
            position = append(didl)
            if position == 4:
                self.p.queue[2] = entry('x-file:replacement')
            return position

        self.p.add_to_queue = replace_during_enqueue
        with self.assertRaisesRegex(RuntimeError, 'queue destination changed'):
            self.c.play()
        self.assertEqual(self.p.plays, [])
        self.assertEqual(self.p.uris(), [FOREIGN, 'x-file:replacement'])
        self.assertIsNone(self.c.owned_url)
        self.assertFalse(self.s.alive())

    def test_start_refuses_an_unreadable_destination(self):
        self.make(QueuePlayer())
        with patch.object(self.p, 'get_queue', side_effect=TimeoutError('offline')):
            with self.assertRaises(TimeoutError):
                self.c.play()
        self.assertEqual(self.p.plays, [])
        self.assertEqual(self.p.stops, 0)
        self.assertFalse(self.s.alive())

    def test_without_metadata_titles_are_track_numbers(self):
        self.make(QueuePlayer(), metadata=None)
        self.playing()
        self.assertIn('<dc:title>Track 3</dc:title>', self.p.didls[2])

    def test_stop_removes_only_our_block(self):
        self.make(QueuePlayer())
        self.playing()
        self.c.stop()
        self.assertEqual(self.p.uris(), [FOREIGN])

    def test_changed_entries_are_left_alone(self):
        self.make(QueuePlayer())
        self.playing()
        self.p.queue[2] = entry('x-file:user-replaced')     # track 2 slot changed
        self.c.stop()
        self.assertEqual(self.p.uris(), [FOREIGN, 'x-file:user-replaced'])

    def test_player_follows_skips_in_the_sonos_app(self):
        self.make(QueuePlayer())
        self.playing()
        session = self.s.options['session_id']
        self.p.uri = URL.format(session, 3)                 # app: jump to track 3
        self.c.refresh()
        self.assertEqual((self.c.state.mode, self.c.state.selected_track), (Mode.PLAYING, 3))
        self.assertEqual(self.c.owned_url, URL.format(session, 3))
        self.assertEqual(self.c.status_snapshot()['player']['track'], 3)

    def test_device_next_moves_within_the_block(self):
        self.make(QueuePlayer())
        self.playing()
        session = self.s.options['session_id']
        self.c.change('next')
        self.assertEqual(self.p.uri, URL.format(session, 2))
        self.assertEqual(self.c.state.selected_track, 2)
        self.assertEqual(self.p.stops, 0)
        self.assertEqual(len(self.p.didls), 3)              # nothing re-added

    def test_device_next_is_not_undone_while_sonos_still_reports_the_old_track(self):
        # Right after the seek Sonos may still name the previous track for a
        # moment; following it would turn the display (and the next NEXT) back.
        self.make(QueuePlayer())
        self.playing()
        session = self.s.options['session_id']
        self.c.change('next')
        self.p.uri, self.p.transport = URL.format(session, 1), 'TRANSITIONING'
        self.c.refresh()
        self.assertEqual(self.c.state.selected_track, 2)
        self.assertEqual(self.c.owned_url, URL.format(session, 2))
        self.p.uri, self.p.transport = URL.format(session, 2), 'PLAYING'
        self.c.refresh()
        self.assertEqual(self.c.state.selected_track, 2)
        self.c.change('next')                                # counts from track 2
        self.assertEqual(self.c.state.selected_track, 3)

    def test_app_skip_is_followed_as_soon_as_sonos_reached_the_device_jump(self):
        self.make(QueuePlayer())
        self.playing()
        session = self.s.options['session_id']
        self.c.change('next')
        self.p.transport = 'PLAYING'
        self.c.refresh()                                     # Sonos is on track 2
        self.p.uri = URL.format(session, 3)                  # app: jump to track 3
        self.c.refresh()
        self.assertEqual(self.c.state.selected_track, 3)

    def test_sonos_is_followed_again_once_the_device_jump_had_its_time(self):
        self.make(QueuePlayer())
        self.playing()
        session = self.s.options['session_id']
        now = [1000.0]
        with patch('sonoscdplayer.player.controller.time.monotonic', lambda: now[0]):
            self.c.change('next')
            self.p.uri, self.p.transport = URL.format(session, 1), 'PLAYING'
            self.c.refresh()
            self.assertEqual(self.c.state.selected_track, 2)
            now[0] += 16
            self.c.refresh()
        self.assertEqual(self.c.state.selected_track, 1)
        self.assertEqual(self.c.owned_url, URL.format(session, 1))

    def test_end_of_last_track_with_wrap_is_a_natural_end(self):
        self.make(QueuePlayer())
        self.playing()
        self.p.uri = URL.format(self.s.options['session_id'], 3)
        self.c.refresh()
        self.p.transport, self.p.uri = 'STOPPED', FOREIGN    # queue wrapped to its start
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.STOPPED)
        self.assertEqual(self.p.uris(), [FOREIGN])

    def test_wrap_onto_our_own_first_track(self):
        self.make(QueuePlayer(queue=()))
        self.playing()
        session = self.s.options['session_id']
        self.p.uri = URL.format(session, 3)
        self.c.refresh()
        self.p.transport, self.p.uri = 'STOPPED', URL.format(session, 1)
        self.c.refresh()
        self.assertEqual((self.c.state.mode, self.c.state.selected_track), (Mode.STOPPED, 1))
        self.assertEqual(self.p.uris(), [])

    def test_device_next_seeks_directly_while_the_queue_plays(self):
        # A second play_from_queue would first send Sonos to queue entry 1.
        self.make(QueuePlayer())
        self.playing()
        session = self.s.options['session_id']
        self.assertEqual(self.p.queue_starts, 1)          # the start itself
        self.c.change('next')
        self.p.transport = 'PLAYING'
        self.c.refresh()
        self.c.change('next')
        self.assertEqual(self.p.queue_starts, 1)
        self.assertEqual(self.p.seeks, [3, 4])            # queue positions of tracks 2 and 3
        self.assertEqual(self.p.uri, URL.format(session, 3))
        self.assertEqual(self.c.state.selected_track, 3)

    def test_start_from_a_paused_own_queue_seeks_directly(self):
        player = QueuePlayer()
        player.media_uri = 'x-rincon-queue:TEST_UID#0'    # user queue paused/stopped
        self.make(player)
        self.c.state = self.c.state.select(2)
        self.playing()
        self.assertEqual((player.queue_starts, player.seeks), (0, [3]))
        self.assertEqual(player.uri, URL.format(self.s.options['session_id'], 2))

    def test_another_speakers_queue_is_not_taken_as_ours(self):
        player = QueuePlayer()
        player.media_uri = 'x-rincon-queue:OTHER_UID#0'
        self.make(player)
        self.playing()
        self.assertEqual((player.queue_starts, player.seeks), (1, []))

    def end_of_disc(self, *, elapsed, track=3, wrap_to=None):
        self.make(QueuePlayer())
        self.playing()
        session = self.s.options['session_id']
        self.p.uri = URL.format(session, track)
        self.c.refresh()
        self.c._display_progress = {'elapsed_seconds': elapsed, 'duration_seconds': 200}
        self.p.transport = 'STOPPED'
        if wrap_to is not None:
            self.p.uri = wrap_to
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.STOPPED)
        return self.c.state.selected_track

    def test_after_the_last_track_the_counter_returns_to_track_one(self):
        self.assertEqual(self.end_of_disc(elapsed=198), 1)

    def test_after_a_wrap_to_a_foreign_entry_the_counter_returns_to_track_one(self):
        self.assertEqual(self.end_of_disc(elapsed=5, wrap_to=FOREIGN), 1)

    def give_up_on_last_track(self, *, elapsed, age):
        self.make(QueuePlayer())
        self.playing()
        session = self.s.options['session_id']
        self.p.uri = URL.format(session, 3)
        self.c.refresh()
        # Last position read while playing; Sonos then buffered and gave up.
        self.c._last_playing_position = (
            3, {'elapsed_seconds': elapsed, 'duration_seconds': 200}, time.monotonic() - age)
        self.c._display_progress = None
        self.p.transport, self.p.uri = 'STOPPED', URL.format(session, 1)  # queue wrapped
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.STOPPED)
        return self.c.state.selected_track

    def test_sonos_giving_up_on_the_last_track_is_not_the_end_of_the_disc(self):
        # E.g. the CD read slower than playback: the track stays selected.
        self.assertEqual(self.give_up_on_last_track(elapsed=74, age=30), 3)

    def test_wrap_after_the_last_track_played_out_is_the_end_of_the_disc(self):
        self.assertEqual(self.give_up_on_last_track(elapsed=197, age=3), 1)

    def test_an_old_position_does_not_decide(self):
        self.assertEqual(self.give_up_on_last_track(elapsed=74, age=600), 1)

    def test_stop_in_the_app_during_the_last_track_keeps_it(self):
        self.assertEqual(self.end_of_disc(elapsed=60), 3)

    def test_stop_in_the_app_earlier_in_the_disc_keeps_the_track(self):
        self.assertEqual(self.end_of_disc(elapsed=198, track=2), 2)

    def test_play_removes_entries_of_earlier_sessions_of_our_server(self):
        # Left behind after a network failure; invisible in the Sonos app.
        old = 'a' * 32
        other_device = 'http://192.0.2.99:8765/session/{}/track/1.wav'.format(old)
        queue = (FOREIGN, URL.format(old, 1), other_device, URL.format(old, 2),
                 'http://192.0.2.10:8765/track/4.wav',            # before session addresses
                 'http://192.0.2.10:8765/cover/x.jpg')            # not a track path
        self.make(QueuePlayer(queue))
        self.playing()
        session = self.s.options['session_id']
        self.assertEqual(self.p.uris(), [FOREIGN, other_device,
                                         'http://192.0.2.10:8765/cover/x.jpg'] + block(session))

    def test_stale_sweep_keeps_the_current_session(self):
        from sonoscdplayer.sonos.track_metadata import remove_stale_streams
        current = 'b' * 32
        player = QueuePlayer((URL.format(current, 1), FOREIGN, URL.format('c' * 32, 3)))
        self.assertEqual(remove_stale_streams(player, 'http://192.0.2.10:8765', current), 1)
        self.assertEqual(player.uris(), [URL.format(current, 1), FOREIGN])

    def test_stale_sweep_touches_nothing_when_the_queue_cannot_be_read(self):
        from sonoscdplayer.sonos.track_metadata import remove_stale_streams
        player = QueuePlayer((URL.format('c' * 32, 1),))
        def broken(**_kw):
            raise TimeoutError('speaker gone')
        player.get_queue = broken
        self.assertEqual(remove_stale_streams(player, 'http://192.0.2.10:8765', 'd' * 32), 0)
        self.assertEqual(len(player.queue), 1)

    def test_foreign_takeover_is_still_an_error(self):
        self.make(QueuePlayer())
        self.playing()
        self.p.queue.pop()                                  # our last entry removed by user
        self.p.transport, self.p.uri = 'STOPPED', FOREIGN
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.ERROR)

    def test_foreign_uri_while_playing_is_an_error(self):
        self.make(QueuePlayer())
        self.playing()
        self.p.uri = FOREIGN                                # user played own music
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.ERROR)

    def test_startup_failure_removes_our_block(self):
        self.make(QueuePlayer())
        self.c.play()
        self.p.transport = 'STOPPED'                    # Sonos never started
        for later in (30, 36):
            with patch('sonoscdplayer.player.controller.time.monotonic',
                       return_value=self.c.start_monotonic + later):
                self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.ERROR)
        self.assertEqual(self.p.uris(), [FOREIGN])
        self.assertIsNone(self.c._queue_block)

    def test_resume_in_the_app_between_two_reads_is_no_error(self):
        """refresh read PAUSED_PLAYBACK, the ownership check then saw
        TRANSITIONING because the user pressed play in the Sonos app."""
        self.make(QueuePlayer())
        self.playing()
        self.p.transport = 'PAUSED_PLAYBACK'
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.PAUSED)
        states = iter(['PAUSED_PLAYBACK', 'TRANSITIONING'])
        original = self.p.get_current_transport_info
        self.p.get_current_transport_info = lambda: {
            'current_transport_state': next(states, 'PLAYING')}
        self.c.refresh()                                # race: no ERROR
        self.assertEqual(self.c.state.mode, Mode.PAUSED)
        self.p.get_current_transport_info = original
        self.p.transport = 'PLAYING'
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.PLAYING)

    def test_foreign_uri_while_paused_is_still_an_error(self):
        self.make(QueuePlayer())
        self.playing()
        self.p.transport, self.p.uri = 'PAUSED_PLAYBACK', FOREIGN
        self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.ERROR)

    def test_start_stuck_in_transitioning_is_given_up_and_released(self):
        """Sonos stayed TRANSITIONING; the device hung until restart."""
        self.make(QueuePlayer())
        self.c.play()
        self.p.transport = 'TRANSITIONING'
        with patch('sonoscdplayer.player.controller.time.monotonic', return_value=self.c.start_monotonic + 10):
            self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.STARTING)
        with patch('sonoscdplayer.player.controller.time.monotonic', return_value=self.c.start_monotonic + 31):
            self.c.refresh()
        self.assertEqual(self.c.state.mode, Mode.ERROR)
        self.assertEqual(self.p.uris(), [FOREIGN])           # our block removed
        self.assertFalse(self.s.alive())
        self.assertTrue(self.c.can_reset())                  # STOP / PLAY can clear it
        self.assertEqual(self.p.stops, 0)                    # no Sonos STOP sent

    def test_shuffle_repeat_or_off_uses_direct_uri(self):
        for player, use_queue in ((QueuePlayer(mode='SHUFFLE'), True),
                                  (QueuePlayer(mode='REPEAT_ALL'), True),
                                  (QueuePlayer(), False)):
            with self.subTest(mode=player.play_mode, use_queue=use_queue):
                self.make(player, use_queue=use_queue)
                self.c.play()
                self.assertEqual(player.uris(), [FOREIGN])
                self.assertEqual(len(player.direct), 1)
                self.assertNotIn('disc', self.s.options)

    def test_failed_enqueue_takes_back_partial_block(self):
        player = QueuePlayer()
        original = player.add_to_queue

        def flaky(didl):
            if len(player.didls) == 2:
                raise RuntimeError('UPnP 701')
            return original(didl)
        player.add_to_queue = flaky
        self.make(player)
        with self.assertRaises(RuntimeError):
            self.c.play()
        self.assertEqual(player.uris(), [FOREIGN])
        self.assertEqual(self.c.state.mode, Mode.ERROR)
        self.assertIsNone(self.c._queue_block)

    def test_config(self):
        self.assertTrue(use_queue_from_config({}))
        self.assertFalse(use_queue_from_config({'sonos': {'use_queue': False}}))
        with self.assertRaises(ValueError):
            use_queue_from_config({'sonos': {'use_queue': 'yes'}})


if __name__ == '__main__':
    unittest.main()
