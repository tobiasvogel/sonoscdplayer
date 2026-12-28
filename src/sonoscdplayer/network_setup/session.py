"""State machine of one WLAN setup.

idle -> preparing -> hotspot -> connecting -> connected
                        ^            |
                        +-- failed --+   (hotspot restarts, same password)
hotspot -> idle after 15 min or on cancel (CONNECT held again).

On-device entry (encoder press on the hotspot screen):
hotspot -> scanning -> choosing -> connecting -> connected
              (hotspot ends)  ^         |
                              +-failed--+   (back to the list/password entry)
choosing -> preparing -> hotspot ("Back"); choosing -> idle after 15 min
without input. The list, password entry etc. are UI state in the menu.
All NetworkManager work runs in worker threads; the UI only reads snapshots.
"""
from __future__ import annotations

from dataclasses import dataclass
import secrets
import threading
import traceback
import time

from sonoscdplayer.network_setup.nm import NetworkManagerError, valid_password, valid_ssid

HOTSPOT_SECONDS = 15 * 60
CONNECTED_SHOW_SECONDS = 6.0
HANDOVER_SECONDS = 2.0
RADIO_SETTLE_SECONDS = 1.0   # after the hotspot ends, before scanning again
SCAN_RETRY_SECONDS = 3.0     # an empty scan is repeated once after this
SSID_PREFIX = 'SonosCDPlayer-'
# No 0/O, 1/I/L: the password is read off a small display.
PASSWORD_ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ'
PASSWORD_LENGTH = 8


def new_password():
    """A random password for the setup hotspot."""
    return ''.join(secrets.choice(PASSWORD_ALPHABET) for _ in range(PASSWORD_LENGTH))


@dataclass(frozen=True)
class SetupSnapshot:
    # idle, preparing, hotspot, scanning, choosing, connecting, connected, unavailable
    """State of the setup for the display and the web page."""
    state: str = 'idle'
    hotspot_ssid: str = ''
    password: str = ''
    address: str = ''
    url: str = ''
    network_ssid: str = ''       # WLAN being connected / connected to
    error: str = ''              # '', 'connect_failed', 'hotspot_failed', 'no_wifi'
    remaining: int = 0           # seconds until the hotspot ends
    networks: tuple = ()
    manual: bool = False         # on-device entry instead of the web page
    saved: tuple = ()            # SSIDs with a stored profile (on-device entry)


class SetupSession:
    """One WLAN setup: hotspot, network list, connecting, timeout.

    Started with CONNECT (held 10 s) or from the menu, driven by the display service
    and the setup web page. NetworkManager work goes through ``NetworkManagerCommands``.
    """
    def __init__(self, network_manager, *, clock=time.monotonic, web_factory=None,
                 password_factory=new_password, hotspot_seconds=HOTSPOT_SECONDS, log=print,
                 sleep=time.sleep):
        self._network_manager = network_manager
        self._clock = clock
        self._web_factory = web_factory
        self._password_factory = password_factory
        self._hotspot_seconds = hotspot_seconds
        self._log = log
        self._lock = threading.RLock()
        self._snap = SetupSnapshot()
        self._device = None
        self._deadline = 0.0
        self._shown_until = 0.0
        self._web = None
        self._worker = None
        self._setup_generation = 0
        self._sleep = sleep
        self._identity = None        # (hotspot ssid, password, networks)

    # ---- read side -------------------------------------------------------
    def snapshot(self):
        """Current state, with the remaining hotspot time."""
        with self._lock:
            snap = self._snap
            if snap.state in ('hotspot', 'choosing'):
                remaining = max(0, int(self._deadline - self._clock()))
                snap = SetupSnapshot(**{**snap.__dict__, 'remaining': remaining})
            return snap

    @property
    def active(self):
        """True while a setup is running."""
        return self.snapshot().state != 'idle'

    # ---- control ---------------------------------------------------------
    def start(self):
        """Begin a setup (CONNECT 10 s / menu). Ignored while one is running."""
        with self._lock:
            if self._snap.state not in ('idle', 'unavailable'):
                return False
            self._setup_generation += 1
            setup_generation = self._setup_generation
            self._snap = SetupSnapshot(state='preparing')
        self._spawn(self._prepare, setup_generation)
        return True

    def cancel(self):
        """End the setup now; NetworkManager reconnects known networks itself."""
        with self._lock:
            if self._snap.state in ('idle',):
                return False
            self._setup_generation += 1
            self._snap = SetupSnapshot()
        self._spawn(self._teardown, None)
        return True

    def submit(self, ssid, password):
        """Called by the web page. Returns an error key or ''."""
        if not valid_ssid(ssid):
            return 'invalid_ssid'
        if not valid_password(password):
            return 'invalid_password'
        with self._lock:
            if self._snap.state != 'hotspot':
                return 'not_ready'
            self._setup_generation += 1
            setup_generation = self._setup_generation
            hidden = ssid not in {network.ssid for network in self._snap.networks}
            self._snap = SetupSnapshot(**{**self._snap.__dict__, 'state': 'connecting',
                                          'network_ssid': ssid, 'error': ''})
        self._spawn(self._connect, setup_generation, ssid, password, hidden)
        return ''

    # ---- on-device entry ----------------------------------------
    def manual(self):
        """End the hotspot and offer the network list on the display."""
        with self._lock:
            if self._snap.state != 'hotspot':
                return False
            self._setup_generation += 1
            setup_generation = self._setup_generation
            previous = self._snap.networks
            self._snap = SetupSnapshot(state='scanning', manual=True)
        self._spawn(self._scan_manual, setup_generation, previous)
        return True

    def rescan(self):
        """Search again from the on-device list (e.g. a phone hotspot switched on later)."""
        with self._lock:
            if self._snap.state != 'choosing':
                return False
            self._setup_generation += 1
            setup_generation = self._setup_generation
            previous = self._snap.networks
            self._snap = SetupSnapshot(state='scanning', manual=True)
        self._spawn(self._scan_manual, setup_generation, previous, False)
        return True

    def back_to_hotspot(self):
        """From the on-device list back to the hotspot (same name and password)."""
        with self._lock:
            if self._snap.state != 'choosing' or self._identity is None:
                return False
            self._setup_generation += 1
            setup_generation = self._setup_generation
            self._snap = SetupSnapshot(state='preparing')
        self._spawn(self._restart_hotspot, setup_generation)
        return True

    def connect_manual(self, ssid, password=None, *, hidden=False):
        """Connect from the display; password None uses a stored profile."""
        if not valid_ssid(ssid):
            return 'invalid_ssid'
        if password is not None and not valid_password(password):
            return 'invalid_password'
        with self._lock:
            if self._snap.state != 'choosing':
                return 'not_ready'
            self._setup_generation += 1
            setup_generation = self._setup_generation
            self._snap = SetupSnapshot(**{**self._snap.__dict__, 'state': 'connecting',
                                          'network_ssid': ssid, 'error': ''})
        self._spawn(self._connect_manual, setup_generation, ssid, password, hidden)
        return ''

    def touch(self):
        """Input on the display: the 15 minutes start again."""
        with self._lock:
            if self._snap.state == 'choosing':
                self._deadline = self._clock() + self._hotspot_seconds

    def tick(self):
        """Call regularly (UI loop): ends an unused hotspot, hides 'connected'."""
        now = self._clock()
        with self._lock:
            state = self._snap.state
            if state in ('hotspot', 'choosing') and now >= self._deadline:
                self._log('[netsetup] setup timed out')
                expired = True
            elif state in ('connected', 'unavailable') and now >= self._shown_until:
                self._snap = SetupSnapshot()
                return
            else:
                return
        if expired:
            self.cancel()

    # ---- workers ---------------------------------------------------------
    def join(self, timeout=5.0):
        """Wait for the current worker (tests, orderly shutdown)."""
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join(timeout)

    def _spawn(self, step, *args):
        worker = threading.Thread(target=self._run_guarded, args=(step, *args),
                                  name='netsetup', daemon=True)
        with self._lock:
            self._worker = worker
            worker.start()

    def _run_guarded(self, step, *args):
        """Run one worker step; any error it did not expect ends the setup cleanly.

        The steps handle NetworkManager errors themselves. Anything else (for
        example the setup web page cannot open its port) would otherwise leave
        the setup in "preparing", "scanning" or "connecting" for good, with the
        hotspot running and a new start ignored.
        """
        try:
            step(*args)
        except Exception as exc:
            self._log(f'[netsetup] setup failed: {type(exc).__name__}: {exc}')
            self._log(traceback.format_exc().rstrip())
            setup_generation = args[0] if args and type(args[0]) is int else None
            if setup_generation is not None:
                self._failed(setup_generation, 'hotspot_failed')
            try:
                self._teardown(None)
            except Exception as cleanup:
                self._log(f'[netsetup] cleanup failed: {type(cleanup).__name__}')

    def _current(self, setup_generation):
        with self._lock:
            return setup_generation == self._setup_generation

    def _prepare(self, setup_generation):
        try:
            device = self._network_manager.wifi_device()
            if device is None:
                with self._lock:
                    if self._current(setup_generation):
                        self._snap = SetupSnapshot(state='unavailable', error='no_wifi')
                        self._shown_until = self._clock() + CONNECTED_SHOW_SECONDS
                return
            self._device = device
            # Scan first: the WLAN chip cannot scan while it is the hotspot.
            networks = tuple(self._network_manager.scan(device))
            ssid = SSID_PREFIX + self._network_manager.hardware_suffix(device)
            password = self._password_factory()
            self._start_hotspot(setup_generation, ssid, password, networks, error='')
        except NetworkManagerError as exc:
            self._log(f'[netsetup] {exc}')
            with self._lock:
                if self._current(setup_generation):
                    self._snap = SetupSnapshot(state='unavailable', error='hotspot_failed')
                    self._shown_until = self._clock() + CONNECTED_SHOW_SECONDS
            self._stop_web()

    def _start_hotspot(self, setup_generation, ssid, password, networks, *, error):
        self._identity = (ssid, password, networks)
        try:
            self._network_manager.start_hotspot(self._device, ssid, password)
            address = self._network_manager.hotspot_address(self._device)
            url = self._start_web(address)
        except NetworkManagerError:
            # A profile can already be active when the address lookup fails.
            if self._current(setup_generation):
                self._teardown(None)
            raise
        with self._lock:
            if not self._current(setup_generation):
                stale = True
            else:
                stale = False
                self._deadline = self._clock() + self._hotspot_seconds
                self._snap = SetupSnapshot(state='hotspot', hotspot_ssid=ssid, password=password,
                                           address=address, url=url, error=error,
                                           networks=networks)
        if stale:  # cancelled meanwhile
            self._teardown(None)
        else:
            self._log('[netsetup] hotspot active')

    def _connect(self, setup_generation, ssid, password, hidden=False):
        snap = self.snapshot()
        self._sleep(HANDOVER_SECONDS)  # let the answer page reach the phone first
        if not self._current(setup_generation):
            return                     # cancelled meanwhile: change nothing
        self._stop_web()
        try:
            self._network_manager.stop_hotspot()
            self._network_manager.connect(self._device, ssid, password, hidden=hidden)
        except NetworkManagerError as exc:
            self._log(f'[netsetup] {exc}')
            if not self._current(setup_generation):
                return
            try:  # back to the hotspot with the same name and password
                self._start_hotspot(setup_generation, snap.hotspot_ssid, snap.password,
                                    snap.networks, error='connect_failed')
            except NetworkManagerError as again:
                self._log(f'[netsetup] {again}')
                with self._lock:
                    if self._current(setup_generation):
                        self._snap = SetupSnapshot(state='unavailable', error='hotspot_failed')
                        self._shown_until = self._clock() + CONNECTED_SHOW_SECONDS
            return
        with self._lock:
            if self._current(setup_generation):
                self._snap = SetupSnapshot(state='connected', network_ssid=ssid)
                self._shown_until = self._clock() + CONNECTED_SHOW_SECONDS
        self._log('[netsetup] connected to the new network')

    def _failed(self, setup_generation, error):
        with self._lock:
            if self._current(setup_generation):
                self._snap = SetupSnapshot(state='unavailable', error=error)
                self._shown_until = self._clock() + CONNECTED_SHOW_SECONDS

    def _scan_manual(self, setup_generation, previous, end_hotspot=True):
        if end_hotspot:
            self._stop_web()
            try:
                self._network_manager.stop_hotspot()
            except NetworkManagerError as exc:
                self._log(f'[netsetup] {exc}')
        self._sleep(RADIO_SETTLE_SECONDS)
        networks = tuple(self._network_manager.scan(self._device))
        if not networks:
            # Right after the hotspot the radio may still be busy: one more try,
            # then keep the old list.
            self._sleep(SCAN_RETRY_SECONDS)
            networks = tuple(self._network_manager.scan(self._device)) or previous
        saved = tuple(sorted(self._network_manager.saved_profiles()))
        with self._lock:
            if self._current(setup_generation):
                self._deadline = self._clock() + self._hotspot_seconds
                self._snap = SetupSnapshot(state='choosing', manual=True,
                                           networks=networks, saved=saved)

    def _restart_hotspot(self, setup_generation):
        ssid, password, networks = self._identity
        try:
            self._start_hotspot(setup_generation, ssid, password, networks, error='')
        except NetworkManagerError as exc:
            self._log(f'[netsetup] {exc}')
            self._failed(setup_generation, 'hotspot_failed')
            self._stop_web()

    def _connect_manual(self, setup_generation, ssid, password, hidden):
        if not self._current(setup_generation):
            return                     # cancelled before the worker ran
        try:
            if password is None:
                self._network_manager.connect_saved(self._device, ssid)
            else:
                self._network_manager.connect(self._device, ssid, password, hidden=hidden)
        except NetworkManagerError as exc:
            self._log(f'[netsetup] {exc}')
            with self._lock:
                if self._current(setup_generation):
                    self._deadline = self._clock() + self._hotspot_seconds
                    self._snap = SetupSnapshot(**{**self._snap.__dict__, 'state': 'choosing',
                                                  'error': 'connect_failed'})
            return
        with self._lock:
            if self._current(setup_generation):
                self._snap = SetupSnapshot(state='connected', network_ssid=ssid)
                self._shown_until = self._clock() + CONNECTED_SHOW_SECONDS
        self._log('[netsetup] connected to the chosen network')

    def _teardown(self, _unused):
        self._stop_web()
        try:
            self._network_manager.stop_hotspot()
        except NetworkManagerError as exc:
            self._log(f'[netsetup] {exc}')

    # ---- web page ----------------------------------------------------------
    def _start_web(self, address):
        self._stop_web()
        if self._web_factory is None:
            return f'http://{address}'
        web = self._web_factory(self, address)
        with self._lock:
            self._web = web
        return web.url

    def _stop_web(self):
        with self._lock:
            web, self._web = self._web, None
        if web is not None:
            web.stop()
