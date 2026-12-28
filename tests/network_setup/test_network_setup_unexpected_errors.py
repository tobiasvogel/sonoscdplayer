"""A setup step that fails unexpectedly ends the setup; it never hangs with the hotspot on."""
import unittest

from test_network_setup import FakeNm, make_session


class UnexpectedErrorTests(unittest.TestCase):
    def test_address_failure_after_hotspot_start_removes_the_profile(self):
        from sonoscdplayer.network_setup.nm import NetworkManagerError

        nm = FakeNm()
        session, _clock, webs = make_session(nm)

        def missing_address(_device):
            raise NetworkManagerError('address lookup failed')

        nm.hotspot_address = missing_address
        session.start()
        session.join()
        self.assertEqual(session.snapshot().state, 'unavailable')
        self.assertEqual([entry[0] for entry in nm.log], ['hotspot', 'stop'])
        self.assertFalse(webs)

    def test_web_page_failure_ends_the_setup_and_the_hotspot(self):
        nm = FakeNm()
        logged = []
        session, clock, _webs = make_session(nm)
        session._log = logged.append

        def failing_web(_session, _address):
            raise OSError(98, 'Address already in use')
        session._web_factory = failing_web
        self.assertTrue(session.start())
        session.join()
        snap = session.snapshot()
        self.assertEqual((snap.state, snap.error), ('unavailable', 'hotspot_failed'))
        self.assertEqual(nm.log[-1], ('stop',), 'the hotspot is switched off again')
        self.assertTrue(any('setup failed: OSError' in line for line in logged))
        # The failure is shown for a while, then the setup can start again.
        clock.now += 3600
        session.tick()
        self.assertEqual(session.snapshot().state, 'idle')
        session._web_factory = lambda _session, address: type(
            'Web', (), {'url': f'http://{address}', 'stop': lambda self: None})()
        self.assertTrue(session.start())
        session.join()
        self.assertEqual(session.snapshot().state, 'hotspot')

    def test_unexpected_error_while_scanning_does_not_leave_scanning(self):
        nm = FakeNm()
        session, _clock, _webs = make_session(nm)
        session.start()
        session.join()

        def broken_scan(_device):
            raise RuntimeError('radio driver gone')
        nm.scan = broken_scan
        session.manual()
        session.join()
        self.assertEqual(session.snapshot().state, 'unavailable')
        self.assertTrue(session.start())    # a new start is accepted again

    def test_unexpected_error_in_a_cancelled_setup_does_not_overwrite_idle(self):
        nm = FakeNm()
        session, _clock, _webs = make_session(nm)

        def wifi_device_then_cancelled():
            session.cancel()
            raise RuntimeError('late failure')
        nm.wifi_device = wifi_device_then_cancelled
        session.start()
        session.join()
        session.join()
        self.assertEqual(session.snapshot().state, 'idle')


if __name__ == '__main__':
    unittest.main()
