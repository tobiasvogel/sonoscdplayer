"""The track server keeps only generations whose reader may still run (for shutdown)."""
from types import SimpleNamespace

from sonoscdplayer.audio.track_http_server import TrackServer, TrackStream


class FakeStream:
    def __init__(self, running):
        self.running = running

    def is_running(self):
        return self.running


def test_finished_generations_are_forgotten_and_the_new_one_is_kept():
    finished, still_running, new = FakeStream(False), FakeStream(True), FakeStream(False)
    server = SimpleNamespace(_running_streams=[finished, still_running])
    TrackServer._remember_running_stream_locked(server, new)
    assert server._running_streams == [still_running, new]


def test_many_pauses_do_not_collect_generations():
    server = SimpleNamespace(_running_streams=[FakeStream(False)])
    for _ in range(50):
        TrackServer._remember_running_stream_locked(server, FakeStream(False))
    assert len(server._running_streams) == 1


def test_a_stream_that_never_started_is_not_running():
    stream = TrackStream(4 * 588 * 100, 4 * 1024 * 1024, ['unused'])
    assert stream.is_running() is False
