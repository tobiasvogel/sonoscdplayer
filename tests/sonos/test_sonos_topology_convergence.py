"""Group recovery: tolerate stale views, never authorize a stale unjoin."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from sonoscdplayer.sonos import groups


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []
        self.on_sleep = lambda: None

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        assert seconds > 0
        self.sleeps.append(seconds)
        self.now += seconds
        assert self.now <= 4.0, 'topology convergence must be bounded'
        self.on_sleep()


class Speaker:
    def __init__(self, topology, uid):
        self.topology, self.uid = topology, uid
        self.transport = 'STOPPED'
        self.unjoin = Mock(side_effect=self.detach)
        self.stop = Mock()

    @property
    def group(self):
        return self.topology.view(self.uid)

    def detach(self):
        self.topology.leaders[self.uid] = self.uid

    def get_current_transport_info(self):
        return {'current_transport_state': self.transport}


class Topology:
    def __init__(self):
        self.leaders = dict(A='A', B='A', C='A', D='D')
        self.devices = {uid: Speaker(self, uid) for uid in self.leaders}
        self.clock = Clock()
        self.stale = True
        self.fail_read = False
        self.stale_reads = 0

    def view(self, uid):
        leader = self.leaders[uid]
        members = [self.devices[u] for u, coord in self.leaders.items()
                   if coord == leader]
        # B already sees itself standalone, but C still sees the old group.
        if uid == 'C' and self.leaders['B'] == 'B':
            if self.fail_read:
                raise TimeoutError('topology unavailable')
            if self.stale and leader == 'A':
                self.stale_reads += 1
                members.append(self.devices['B'])
        return NS(coordinator=self.devices[leader], members=members)

    def release(self):
        a, b, c = (self.devices[u] for u in 'ABC')
        result = groups.release(a, {'B': b, 'C': c}, require_stopped=True,
                                sleep=self.clock.sleep, clock=self.clock)
        b.unjoin.assert_called_once_with()
        for speaker in self.devices.values():
            speaker.stop.assert_not_called()
        self.devices['D'].unjoin.assert_not_called()
        return result

    def assert_pending_c(self, result):
        assert result['B'] == 'released'
        assert result['C'].startswith('kept:')
        self.devices['C'].unjoin.assert_not_called()


def test_stale_member_view_converges_before_next_unjoin():
    t = Topology()
    t.clock.on_sleep = lambda: setattr(t, 'stale', False)
    result = t.release()
    assert t.stale_reads >= 1
    assert t.clock.sleeps, 'stale view must be rechecked'
    assert result == {'B': 'released', 'C': 'released'}
    t.devices['C'].unjoin.assert_called_once_with()
    assert t.leaders == dict(A='A', B='B', C='C', D='D')


def test_permanently_stale_view_expires_without_second_unjoin():
    t = Topology()
    result = t.release()
    t.assert_pending_c(result)
    assert t.stale_reads >= 2, 'allow bounded read-only convergence'
    assert 3.0 <= t.clock.now <= 3.25


@pytest.mark.parametrize('change', ['foreign_member', 'transport', 'read_error',
                                    'coordinator', 'rejoin'])
def test_change_during_convergence_aborts_without_second_unjoin(change):
    t = Topology()

    def change_topology():
        t.stale = False
        if change == 'foreign_member':
            t.leaders['D'] = 'A'
        elif change == 'transport':
            t.devices['A'].transport = 'PLAYING'
        elif change == 'read_error':
            t.fail_read = True
        elif change == 'coordinator':
            t.leaders.update(A='C', C='C')
        elif change == 'rejoin':
            t.leaders['B'] = 'A'

    t.clock.on_sleep = change_topology
    result = t.release()
    t.assert_pending_c(result)
    assert t.clock.sleeps, 'exercise change during actual convergence wait'
    assert t.clock.now < 3.0, 'confirmed unsafe change must abort promptly'


def test_confirmed_rejoin_is_not_treated_as_stale_view():
    t = Topology()
    b = t.devices['B']
    # B is confirmed standalone once, then really rejoins when C is read.
    original_view = t.view

    def view(uid):
        if uid == 'C' and b.unjoin.call_count:
            t.leaders['B'] = 'A'
        return original_view(uid)

    t.view = view
    result = t.release()
    t.assert_pending_c(result)
    assert not t.clock.sleeps
