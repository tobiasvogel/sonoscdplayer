"""Drive idleness must depend on local resources, not remote group recovery.

Use the real serialized service and power manager with an injected clock,
synthetic controller/monitor, and an entirely fake motor command runner.
No optical device or Sonos network is accessed.
"""
from contextlib import contextmanager
from queue import Queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from sonoscdplayer.drive.disc_state import DiscMode, DiscStatus
from sonoscdplayer.drive.idle_policy import IdleDrivePolicy
from sonoscdplayer.drive.power import DrivePowerManager
from sonoscdplayer.player.service import _start_power_if_ready, serve
from sonoscdplayer.player.state import Mode, PlayerState
from test_player_service import raw_request, wait_until_listening


def make_controller(mode=Mode.ERROR, *, pending=True, uncertain=False,
                    owned=False, server_active=False, is_disc_audio_reader_active=False,
                    player_attached=False):
    controller = SimpleNamespace(
        state=PlayerState(mode, (1, 2), 2,
                          'ownership lost' if mode == Mode.ERROR else None),
        disc_status=DiscStatus(DiscMode.READY, '/dev/sr0', track_count=2),
        owned_url='http://example.invalid/track.wav' if owned else None,
        player=object() if player_attached else None,
        _joined={'TEST_MEMBER': object()} if pending else {},
        _group_uncertain=uncertain,
        last_transport='PLAYING',
        server=SimpleNamespace(alive=lambda: server_active,
                               is_disc_audio_reader_active=lambda: is_disc_audio_reader_active),
        refresh=Mock(), status_hook=None, note_rejection=Mock(),
        can_reset=Mock(return_value=False), play=Mock(), playpause=Mock(),
    )
    controller.status = lambda: controller.state.mode.value
    controller.status_snapshot = lambda: {
        'player': {'mode': controller.state.mode.value},
        'sonos': {'owned': bool(controller.owned_url),
                  'group_cleanup_pending': bool(controller._joined or controller._group_uncertain)},
        'stream': {'active': controller.server.alive()},
    }
    return controller


def make_power(now=180.0, *, sleeping=False):
    clock = [now]
    commands = []

    def runner(args, **kwargs):
        commands.append(tuple(args))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    manager = DrivePowerManager(
        '/dev/sr0', {'enabled': True, 'strategy': 'keepalive',
                     'interval': 10.0, 'overrides': {},
                     'idle_spin_down_seconds': 180.0},
        runner=runner, device_exists=lambda _device: True,
        clock=lambda: clock[0], active_strategy='keepalive',
        last_start=0.0, _started=True,
        idle_policy=IdleDrivePolicy(idle_seconds=180, last_activity=0),
    )
    manager.supported['start_stop_unit'] = True
    if sleeping:
        manager.idle_policy.stop_attempted = True
        manager.idle_policy.stop_result(acknowledged=True)
    return manager, clock, commands


def make_monitor():
    return Mock(cdtext_pending=False, **{
        'poll.return_value': False,
        'media_removed.return_value': False,
        'validate_before_play.return_value': True,
    })


@contextmanager
def live_service(tmp_path, controller, power, monitor, *, lock_available=True):
    """Synchronize on completed real power ticks; never sleep for the idle deadline."""
    path = str(tmp_path / 'control.sock')
    stop = threading.Event()
    ticks = Queue()
    errors = []
    actual_tick = power.tick

    def tick(**kwargs):
        actual_tick(**kwargs)
        ticks.put(power.clock())

    @contextmanager
    def lock(_device, *, blocking=False):
        assert blocking is False
        yield lock_available() if callable(lock_available) else lock_available

    def run():
        try:
            serve(controller, path, power=power, disc_monitor=monitor,
                  poll_seconds=0.02, stop_event=stop)
        except BaseException as exc:
            errors.append(exc)

    selection = Mock()
    selection.restore.return_value = False
    selection.coordinator_uid.return_value = 'TEST_COORDINATOR'
    selection.member_uids.return_value = ('TEST_MEMBER',)
    with patch('sonoscdplayer.player.service.DashboardPublisher'), \
         patch('sonoscdplayer.player.service.SelectedPlaybackTarget', return_value=selection), \
         patch('sonoscdplayer.drive.power.drive_lock', lock), \
         patch('sonoscdplayer.player.service.drive_lock', lock), \
         patch.object(power, 'tick', side_effect=tick):
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            wait_until_listening(path)
            yield path, ticks
        finally:
            stop.set()
            thread.join(timeout=5)
            assert not thread.is_alive(), 'service did not stop'
            assert not errors


@pytest.mark.parametrize('mode,pending,uncertain', [
    (Mode.ERROR, True, False),
    (Mode.ERROR, False, True),
    (Mode.ERROR, False, False),
    (Mode.STOPPED, True, False),
    (Mode.STOPPED, False, True),
    (Mode.STOPPED, False, False),
])
def test_local_idle_deadline_and_no_automatic_wake(tmp_path, mode, pending, uncertain):
    controller = make_controller(mode, pending=pending, uncertain=uncertain)
    power, clock, commands = make_power(now=179.0)
    monitor = make_monitor()
    with live_service(tmp_path, controller, power, monitor) as (path, ticks):
        ticks.get(timeout=5)
        assert not power.idle_policy.stop_attempted, 'must respect the idle deadline'
        clock[0] = 180.0
        # Two completed ticks at/after the deadline also check one-shot STOP.
        observed = 0
        while observed < 2:
            if ticks.get(timeout=5) >= 180:
                observed += 1
        assert power.idle_policy.spun_down, 'local idle deadline must allow motor STOP'
        assert power.idle_policy.stop_attempted
        assert [args[1] for args in commands].count('--stop') == 1
        assert commands[-1][1] == '--stop', 'no automatic START after STOP'
        assert controller.state.mode == mode
        assert bool(controller._joined) is pending
        assert controller._group_uncertain is uncertain
        controller.play.assert_not_called()
        controller.playpause.assert_not_called()
        # A passive status request must not wake the drive.
        assert raw_request(path, {'command': 'status'}, timeout=5)['ok'] is True
        ticks.get(timeout=5)
        assert commands[-1][1] == '--stop'


@pytest.mark.parametrize('mode,resources', [
    (Mode.STARTING, {}),
    (Mode.PLAYING, {}),
    (Mode.PAUSED, {}),
    (Mode.ERROR, {'owned': True}),
    (Mode.ERROR, {'server_active': True}),
    (Mode.ERROR, {'is_disc_audio_reader_active': True}),
    (Mode.ERROR, {'player_attached': True}),
])
def test_local_activity_still_prevents_motor_stop(tmp_path, mode, resources):
    controller = make_controller(mode, pending=False, **resources)
    power, _, commands = make_power()
    with live_service(tmp_path, controller, power, make_monitor()) as (_, ticks):
        ticks.get(timeout=5)
        ticks.get(timeout=5)
        assert not power.idle_policy.spun_down
        assert not power.idle_policy.stop_attempted
        assert not any(args[1] == '--stop' for args in commands)


@pytest.mark.parametrize('mode,pending', [(Mode.STOPPED, False), (Mode.ERROR, True)])
def test_busy_drive_lock_defers_motor_stop_until_available(tmp_path, mode, pending):
    controller = make_controller(mode, pending=pending)
    power, _, commands = make_power()
    available = [False]
    with live_service(tmp_path, controller, power, make_monitor(),
                      lock_available=lambda: available[0]) as (_, ticks):
        ticks.get(timeout=5)
        ticks.get(timeout=5)
        assert not power.idle_policy.stop_attempted
        assert not power.idle_policy.spun_down
        assert commands == []
        available[0] = True
        ticks.get(timeout=5)
        ticks.get(timeout=5)
        assert power.idle_policy.spun_down, 'retry a STOP that was never sent'
        assert [args[1] for args in commands] == ['--stop']


@pytest.mark.parametrize('mode', [Mode.ERROR, Mode.STOPPED])
def test_deferred_power_start_does_not_require_remote_cleanup(mode):
    controller = make_controller(mode)
    manager = Mock(device='/dev/sr0', _started=False)

    @contextmanager
    def lock(_device, *, blocking=False):
        assert blocking is False
        yield True

    with patch('sonoscdplayer.player.service.drive_lock', lock):
        assert _start_power_if_ready(manager, controller, make_monitor())
    manager.start.assert_called_once_with()


@pytest.mark.parametrize('verified', [True, False])
@pytest.mark.parametrize('command', [
    'play-selected', 'play', 'playpause',
    ' PLAY-SELECTED ', ' PLAY ', ' PLAYPAUSE ',
])
def test_direct_recovery_play_requires_verified_wake(tmp_path, command, verified):
    controller = make_controller()
    power, _, commands = make_power(sleeping=True)
    monitor = make_monitor()
    sequence = []

    def verify(*args, **kwargs):
        sequence.append('wake verification')
        return verified

    def validate(_controller):
        sequence.append('media validation')
        return not power.idle_policy.play_must_wait

    def play(*args, **kwargs):
        sequence.append('controller play')

    monitor.validate_before_play.side_effect = validate
    controller.play.side_effect = play
    controller.playpause.side_effect = play
    normalized = command.strip().lower()
    request = {'command': command}
    if normalized != 'play-selected':
        request['uid'] = 'TEST_COORDINATOR'
    with patch('sonoscdplayer.player.service.wait_for_woken_disc', side_effect=verify):
        with live_service(tmp_path, controller, power, monitor) as (path, ticks):
            ticks.get(timeout=5)
            reply = raw_request(path, request, timeout=5)
            assert reply['ok'] is verified, reply
            assert [args[1] for args in commands] == ['--start']
            if verified:
                assert sequence == ['wake verification', 'media validation', 'controller play']
                if normalized == 'play-selected':
                    controller.play.assert_called_once_with('TEST_COORDINATOR', members=('TEST_MEMBER',))
                    controller.playpause.assert_not_called()
                elif normalized == 'play':
                    controller.play.assert_called_once_with('TEST_COORDINATOR')
                    controller.playpause.assert_not_called()
                else:
                    controller.playpause.assert_called_once_with('TEST_COORDINATOR')
                    controller.play.assert_not_called()
                assert not power.idle_policy.play_must_wait
            else:
                assert sequence == ['wake verification']
                monitor.validate_before_play.assert_not_called()
                controller.play.assert_not_called()
                controller.playpause.assert_not_called()
                assert power.idle_policy.wake_fault_latched
