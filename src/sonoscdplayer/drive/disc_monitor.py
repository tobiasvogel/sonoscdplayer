"""Notice disc changes while the player is idle.

The player service calls DiscMonitor.poll() regularly. It looks at the drive
only while local playback is detached (no reader, stream or attached player),
and reads the table of contents and CD-TEXT when a new disc appears. While the
player plays or the drive sleeps, only media_removed() asks the drive status
(tray open / no disc), so a CD taken out with the drive's own button is
noticed at once. If the USB
drive reappears under another /dev/srN, it is used again only if exactly one
drive with the same USB identity (vendor, product, serial) is found.

Without a drive at startup (USB drive not yet detected, plugged in later)
the monitor looks for one at every idle poll and adopts it once exactly one
drive with a USB serial number has been seen on two polls in a row. From
then on its identity is known, so later disconnects and reconnects (e.g.
a short power dip) go through the same rediscovery as above.
No Sonos commands are sent from here.
"""
from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

from sonoscdplayer.drive.disc_startup import (drive_media_status, optical_devices, CDS_NO_DISC,
                          CDS_TRAY_OPEN, CDS_DRIVE_NOT_READY, CDS_DISC_OK)
from sonoscdplayer.drive.disc_state import DiscMode, DiscStatus
from sonoscdplayer.drive.drive_lock import drive_lock
from sonoscdplayer.drive.usb_identity import usb_identity, recovered_device
from sonoscdplayer.player.state import Mode

# CD-TEXT interrupted by PLAY is read again after the player has been
# stopped and idle this long (a quick PLAY after STOP does not start it).
CDTEXT_RETRY_IDLE_SECONDS = 5.0
# Attempts that did not get the drive (lock held, e.g. by the start buffer).
CDTEXT_RETRY_ATTEMPTS = 3
# A disc whose table of contents cannot be read (a DVD, a data CD, a badly
# scratched CD) is tried again only after these pauses, in case the drive
# was merely slow to get ready; then not again until the tray is opened or
# the disc is to be read again (STOP after an error). Without this limit the
# drive would be read every few seconds, never rest, and each attempt would
# hold up the player for up to the TOC timeout.
UNREADABLE_TOC_RETRY_DELAYS_SECONDS = (10.0, 30.0, 120.0)


def locally_idle_for_disc_io(controller) -> bool:
    """Local media access does not require a resolved remote group."""
    return (controller.state.mode in (Mode.NO_DISC, Mode.STOPPED, Mode.ERROR)
            and not controller.owned_url
            and controller.player is None
            and not controller.server.alive()
            and not controller.server.is_disc_audio_reader_active())


def cdtext_busy(disc_monitor) -> bool:
    """A CD-TEXT read (first, or later after PLAY) is using or waiting for the drive."""
    return (getattr(disc_monitor, 'cdtext_pending', False) is True
            or getattr(disc_monitor, 'cdtext_retry_pending', False) is True)


def idle_for_disc_io(controller) -> bool:
    """Stricter admission where resolved remote groups are also required."""
    return (locally_idle_for_disc_io(controller)
            and not controller._joined
            and not controller._group_uncertain)


def _hashable_toc_identity(disc):
    """Hashable identity of a TOC (DiscTOC is hashable; test doubles may not be)."""
    try:
        hash(disc)
        return disc
    except TypeError:
        return repr(disc)


class DiscMonitor:
    """Watches one drive for disc changes; only the service worker calls poll()."""

    def __init__(self, device, identity, *, media=drive_media_status,
                 toc=None, path_exists=None, read_disc_identity=usb_identity,
                 lock=drive_lock, recover=recovered_device, on_rebind=None,
                 cdtext=None, clock=time.monotonic, find_drives=optical_devices):
        from sonoscdplayer.audio.table_of_contents import read_toc
        self.device = device
        self.identity = identity
        self.media = media
        self.read_toc = toc if toc is not None else read_toc
        self.path_exists = path_exists if path_exists is not None else lambda p: Path(p).exists()
        self.read_disc_identity = read_disc_identity
        self.lock = lock
        self.recover = recover
        self.on_rebind = on_rebind
        self.clock = clock
        # Without a drive at startup: how to list drives, and the drive seen
        # at the previous poll ((device, identity)), adopted when seen twice.
        self.find_drives = find_drives
        self._drive_seen_once = None
        self._reported_drive_without_serial = None
        # Failed TOC reads of the disc in the drive, and when the last failed.
        self._unreadable_toc_failures = 0
        self._last_unreadable_toc_failure_at = None
        self._disconnected = False
        self._disconnect_error = None
        self.loaded_toc = None
        # Optional CD-TEXT reader (device -> read_cdtext() tuple). Runs only
        # here, under the drive lock right after the TOC, never during playback.
        self.read_cdtext = cdtext
        self.loaded_cdtext = None
        # CD-TEXT is read in the background after READY (cd-info can take
        # up to its timeout, or hang on some discs); PLAY cancels it.
        self.cdtext_pending = False
        self._cdtext_thread = None
        self._cdtext_process = None
        self._cdtext_cancel = threading.Event()
        self._cdtext_hangs = set()      # TOCs on which cd-info timed out
        # PLAY came before CD-TEXT was read: read it later, once the player
        # is stopped and idle again (retry_deferred_cdtext). While that later
        # read runs, the titles already shown stay; a result with CD-TEXT is
        # handed out once (take_late_cdtext).
        self.cdtext_deferred_toc = None
        self.cdtext_retry_pending = False
        self._cdtext_retry_attempts = 0
        self._cdtext_idle_since = None
        self._late_cdtext = None
        # TOC of another CD found by a wake verification (see wake_validation).
        self.changed_disc = None
        self._rescan = False

    def request_rescan(self):
        """Read the TOC again at the next idle poll (error recovery)."""
        self._rescan = True
        self._forget_unreadable_toc_failures()

    def _forget_unreadable_toc_failures(self):
        """Another disc, or an explicit request: read the TOC at once again."""
        self._unreadable_toc_failures = 0
        self._last_unreadable_toc_failure_at = None

    def _unreadable_toc_retry_due(self):
        """True if the TOC of an unreadable disc may be read again now."""
        failures = self._unreadable_toc_failures
        if failures == 0 or self._last_unreadable_toc_failure_at is None:
            return True
        if failures > len(UNREADABLE_TOC_RETRY_DELAYS_SECONDS):
            return False                    # wait for the tray or a STOP
        waited = self.clock() - self._last_unreadable_toc_failure_at
        return waited >= UNREADABLE_TOC_RETRY_DELAYS_SECONDS[failures - 1]

    def poll(self, controller) -> bool:
        """Apply a verified idle observation; return whether status changed.

        A missing device clears the previous TOC but is never replaced by a
        different device at this phase. A drive busy under our shared lock
        retains its last observation and cannot start a concurrent query.
        """
        if not locally_idle_for_disc_io(controller):
            return False

        if self.device is None:
            return self._adopt_first_drive(controller)

        if not self.path_exists(self.device):
            # A new device may appear under the same /dev/srN or a new one.
            # First invalidate the stale TOC; only a later poll can rebind.
            if not self._disconnected:
                return self._mark_disconnected(controller)
            return self._recover_or_hold(controller)

        if self._disconnected:
            return self._recover_or_hold(controller)
        try:
            current_id = self.read_disc_identity(self.device)
        except (OSError, ValueError):
            # USB sysfs can disappear between checking the device path and
            # reading its identity. Keep the player alive, but revoke READY.
            return self._mark_disconnected(controller, 'USB identity unavailable')
        if self.identity is not None and current_id != self.identity:
            return self._mark_disconnected(
                controller, 'drive reconnect requires verified identity')

        with self.lock(self.device, blocking=False) as acquired:
            if not acquired:
                return False
            try:
                code = self.media(self.device)
            except (OSError, ValueError) as exc:
                return self._apply(controller, DiscStatus(
                    DiscMode.UNREADABLE, device=self.device,
                    error=f'media status: {type(exc).__name__}: {exc}'))

            if code in (CDS_NO_DISC, CDS_TRAY_OPEN, CDS_DRIVE_NOT_READY):
                # Out, open or loading: whatever comes next is read at once.
                self._forget_unreadable_toc_failures()
            if code == CDS_NO_DISC:
                return self._apply(controller, DiscStatus(DiscMode.NO_DISC, self.device))
            if code == CDS_TRAY_OPEN:
                return self._apply(controller, DiscStatus(DiscMode.EJECTED, self.device))
            if code == CDS_DRIVE_NOT_READY:
                return self._apply(controller, DiscStatus(DiscMode.LOADING, self.device))
            if code != CDS_DISC_OK:
                return self._apply(controller, DiscStatus(
                    DiscMode.UNREADABLE, device=self.device, error='unknown CDROM drive status'))

            # No repeated cdparanoia scans for an already verified disc,
            # unless a wake found that another CD was put in meanwhile.
            current = controller.disc_status
            changed, self.changed_disc = self.changed_disc, None
            rescan, self._rescan = self._rescan, False
            if (changed is None and not rescan and current is not None
                    and current.mode == DiscMode.READY):
                return False
            if (changed is None and not rescan and current is not None
                    and current.mode == DiscMode.UNREADABLE
                    and not self._unreadable_toc_retry_due()):
                return False
            try:
                disc = self.read_toc(self.device)
                if not disc.tracks:
                    raise ValueError('audio TOC has no tracks')
            except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
                self._unreadable_toc_failures += 1
                self._last_unreadable_toc_failure_at = self.clock()
                if self._unreadable_toc_failures > len(UNREADABLE_TOC_RETRY_DELAYS_SECONDS):
                    print('[disc] table of contents still unreadable; not read again '
                          'until the tray is opened or STOP is pressed', flush=True)
                return self._apply(controller, DiscStatus(
                    DiscMode.UNREADABLE, device=self.device,
                    error=f'audio TOC: {type(exc).__name__}: {exc}'))
            self._forget_unreadable_toc_failures()
            self.loaded_toc = disc
            self.start_cdtext(disc)
            controller.state = controller.state.disc_loaded(
                tuple(track.number for track in disc.tracks))
            return self._set_status(controller,
                                    DiscStatus.ready(self.device, len(disc.tracks)))

    def media_removed(self) -> bool:
        """True if the CD was taken out (tray open or no disc), checked passively.

        Used while the player plays or the drive sleeps, when the normal
        poll() must not run. Only the drive status is asked (no TOC, no
        audio); the tested drives answer it without spinning up. Skipped
        (False) while the reader holds the drive or the drive is not the
        verified one.
        """
        if self.device is None or self._disconnected or not self.path_exists(self.device):
            return False
        if self.identity is not None:
            try:
                if self.read_disc_identity(self.device) != self.identity:
                    return False
            except (OSError, ValueError):
                # A passive check must not bring down playback on USB removal.
                return False
        with self.lock(self.device, blocking=False) as acquired:
            if not acquired:
                return False
            try:
                code = self.media(self.device)
            except (OSError, ValueError):
                return False
        return code in (CDS_NO_DISC, CDS_TRAY_OPEN)

    def validate_before_play(self, controller) -> bool:
        """Revalidate physical disc identity at the explicit PLAY boundary.

        A changed, readable CD replaces the old track selection with track 1
        and allows the already explicit PLAY to continue. Missing/unreadable
        media or unverified USB identity blocks PLAY. No Sonos calls are made
        here; the serialized worker prevents concurrent monitor polling.
        """
        if not locally_idle_for_disc_io(controller):
            return False
        current = controller.disc_status
        if self.device is None:
            return False
        if (self._disconnected or self.identity is None or
                current is None or current.mode != DiscMode.READY or
                current.device != self.device or not self.path_exists(self.device)):
            self._mark_disconnected(controller) if not self.path_exists(self.device) else None
            return False
        try:
            current_id = self.read_disc_identity(self.device)
        except (OSError, ValueError):
            self._mark_disconnected(controller, 'USB identity unavailable')
            return False
        if current_id != self.identity:
            self._mark_disconnected(controller,
                                    'drive reconnect requires verified identity')
            return False
        with self.lock(self.device, blocking=False) as acquired:
            if not acquired:
                return False
            try:
                if self.media(self.device) != CDS_DISC_OK:
                    self._apply(controller, DiscStatus(DiscMode.LOADING, self.device))
                    return False
                disc = self.read_toc(self.device)
            except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
                self._apply(controller, DiscStatus(
                    DiscMode.UNREADABLE, self.device,
                    error=f'PLAY revalidation: {type(exc).__name__}: {exc}'))
                return False
            if not disc.tracks:
                self._apply(controller, DiscStatus(
                    DiscMode.UNREADABLE, self.device,
                    error='PLAY revalidation: empty TOC'))
                return False
            self.changed_disc = None
            if self.loaded_toc is None or disc != self.loaded_toc:
                # Play the newly inserted disc only with its freshly validated
                # TOC and a reset selection (track 1), never the old selection.
                # The user's explicit PLAY remains the sole playback trigger.
                self.loaded_toc = disc
                # PLAY waits for nothing extra: no CD-TEXT on this path.
                self.loaded_cdtext = None
                controller.state = controller.state.disc_loaded(
                    tuple(track.number for track in disc.tracks))
                self._set_status(controller,
                                 DiscStatus.ready(self.device, len(disc.tracks)))
                return True
            return True

    @property
    def cdtext_busy(self):
        """A CD-TEXT read (first or later) is using or waiting for the drive."""
        return self.cdtext_pending or self.cdtext_retry_pending

    def start_cdtext(self, disc):
        """Read CD-TEXT of ``disc`` in the background; READY does not wait for it."""
        self.cancel_cdtext(result=None)
        self.loaded_cdtext = None
        self.cdtext_deferred_toc = None
        self._cdtext_retry_attempts = 0
        self._late_cdtext = None
        if self.read_cdtext is None:
            return
        if _hashable_toc_identity(disc) in self._cdtext_hangs:
            self.loaded_cdtext = ('failed', {}, {}, 'cd-info timed out before on this disc; skipped')
            return
        self._cdtext_cancel = threading.Event()
        self.cdtext_pending = True
        self._cdtext_thread = threading.Thread(target=self._cdtext_job, args=(disc, self._cdtext_cancel),
                                               name='cdtext', daemon=True)
        self._cdtext_thread.start()

    def cancel_cdtext(self, *, result=('failed', {}, {}, 'skipped: PLAY or EJECT came first'),
                      read_later=False):
        """Stop a running CD-TEXT read (PLAY or EJECT needs the drive now).

        ``read_later`` (PLAY): read CD-TEXT of this disc again once the player
        is stopped and idle (retry_deferred_cdtext).
        """
        thread = self._cdtext_thread
        if thread is None or not thread.is_alive():
            return
        retrying = self.cdtext_retry_pending
        self._cdtext_cancel.set()
        running_cdtext_process = self._cdtext_process
        if running_cdtext_process is not None and running_cdtext_process.poll() is None:
            running_cdtext_process.kill()
        thread.join(timeout=5)
        if retrying:
            # A later read keeps what is known; PLAY again defers it again.
            self.cdtext_retry_pending = False
            if read_later and self.cdtext_deferred_toc is not None:
                self._cdtext_retry_attempts = max(0, self._cdtext_retry_attempts - 1)
            else:
                self.cdtext_deferred_toc = None
        else:
            if result is not None:
                self.loaded_cdtext = result
            self.cdtext_pending = False
            self.cdtext_deferred_toc = self.loaded_toc if read_later else None
        self._cdtext_idle_since = None
        print('[disc] CD-TEXT read cancelled'
              + ('; read again once stopped' if read_later else ''), flush=True)

    def retry_deferred_cdtext(self, controller, power=None, *, now=None):
        """Read CD-TEXT that PLAY interrupted, once the player is stopped and idle.

        Only for the same disc, only after CDTEXT_RETRY_IDLE_SECONDS of a
        stopped, ready, idle player, never waking a spun-down drive. A read
        that could not get the drive is tried at most CDTEXT_RETRY_ATTEMPTS
        times. Returns whether a read started.
        """
        if (self.cdtext_deferred_toc is None or self.cdtext_busy
                or self.read_cdtext is None):
            return False
        if self.cdtext_deferred_toc != self.loaded_toc:
            self.cdtext_deferred_toc = None         # another disc: its own read ran
            return False
        status = controller.disc_status
        policy = getattr(power, 'idle_policy', None) if power is not None else None
        idle = (controller.state.mode == Mode.STOPPED
                and status is not None and status.mode == DiscMode.READY
                and locally_idle_for_disc_io(controller)
                and not (policy is not None and (policy.spun_down or policy.wake_in_progress
                                                 or policy.wake_fault_latched)))
        now = time.monotonic() if now is None else now
        if not idle:
            self._cdtext_idle_since = None
            return False
        if self._cdtext_idle_since is None:
            self._cdtext_idle_since = now
        if now - self._cdtext_idle_since < CDTEXT_RETRY_IDLE_SECONDS:
            return False
        if self._cdtext_retry_attempts >= CDTEXT_RETRY_ATTEMPTS:
            self.cdtext_deferred_toc = None
            return False
        self._cdtext_retry_attempts += 1
        self._cdtext_cancel = threading.Event()
        self.cdtext_retry_pending = True
        print('[disc] reading CD-TEXT now (PLAY came first before)', flush=True)
        self._cdtext_thread = threading.Thread(
            target=self._cdtext_job, args=(self.loaded_toc, self._cdtext_cancel),
            kwargs={'later': True}, name='cdtext-later', daemon=True)
        self._cdtext_thread.start()
        return True

    def take_late_cdtext(self):
        """(TOC, CD-TEXT) of a later read that found CD-TEXT, handed out once."""
        late, self._late_cdtext = self._late_cdtext, None
        return late

    def _cdtext_job(self, disc, cancel, *, later=False):
        value = None
        ran = False
        try:
            deadline = time.monotonic() + 5
            while not cancel.is_set():
                with self.lock(self.device, blocking=False) as acquired:
                    if acquired:
                        ran = True
                        value = self._call_read_cdtext(cancel)
                        break
                if time.monotonic() >= deadline:
                    break                   # drive stays busy: no CD-TEXT this time
                time.sleep(0.1)
        except Exception:
            value = None                    # CD-TEXT is optional; never blocks READY
        if cancel.is_set():
            return
        if isinstance(value, tuple) and value and value[-1] == 'cd-info timed out':
            self._cdtext_hangs.add(_hashable_toc_identity(disc))
        if later:
            self.cdtext_retry_pending = False
            self._cdtext_idle_since = None
            if ran:
                self.cdtext_deferred_toc = None   # read once; no further attempts
            if (ran and isinstance(value, tuple) and value and value[0] == 'available'
                    and disc == self.loaded_toc):
                self.loaded_cdtext = value
                self._late_cdtext = (disc, value)
            return
        self.loaded_cdtext = value
        self.cdtext_pending = False

    def _call_read_cdtext(self, cancel):
        def run(args, **options):
            timeout = options.get('timeout')
            cdtext_process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                              text=True)
            self._cdtext_process = cdtext_process
            try:
                stdout_text, stderr_text = cdtext_process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                cdtext_process.kill()
                cdtext_process.communicate()
                raise
            finally:
                self._cdtext_process = None
            if cancel.is_set():
                raise OSError('cancelled')
            return subprocess.CompletedProcess(args, cdtext_process.returncode,
                                               stdout_text, stderr_text)
        try:
            return self.read_cdtext(self.device, runner=run)
        except TypeError:
            return self.read_cdtext(self.device)   # a reader without a runner (tests)

    def _recover_or_hold(self, controller):
        # Never guess a drive by /dev/srN or adopt a missing/duplicate serial.
        if self.identity is None:
            return self._mark_disconnected(
                controller, 'USB identity unavailable; manual restart required')
        try:
            device = self.recover(self.identity)
            if (not self.path_exists(device)
                    or self.read_disc_identity(device) != self.identity):
                raise RuntimeError('USB identity not verified after rediscovery')
            # Rebinding a power manager or reader path may fail; remain in
            # NO_DRIVE and retry later instead of publishing a false READY.
            if self.on_rebind is not None:
                self.on_rebind(device)
        except (OSError, RuntimeError, ValueError):
            return self._mark_disconnected(controller)
        self.rebind_verified(device)
        # A new media sample and TOC query follow in a future idle poll;
        # never reuse the old disc's tracks after USB reset.
        return self._set_status(controller, DiscStatus(DiscMode.LOADING, device))

    def _adopt_first_drive(self, controller):
        """No drive yet: adopt one that appeared, if it is unique and identifiable.

        Only a single optical drive with a USB serial number is adopted, and
        only when the same drive was seen at the previous poll too (a drive
        that is just coming up after a power dip is not touched at once).
        """
        try:
            drives = tuple(self.find_drives())
        except OSError:
            drives = ()
        if len(drives) != 1:
            self._drive_seen_once = None
            if not drives:
                return self._set_status(controller, DiscStatus(DiscMode.NO_DRIVE))
            return False                    # several drives: never guess one
        device = drives[0]
        try:
            identity = self.read_disc_identity(device)
        except (OSError, ValueError):
            identity = None
        if identity is None:
            self._drive_seen_once = None
            if self._reported_drive_without_serial != device:
                self._reported_drive_without_serial = device
                print('[drive] optical drive found but it has no USB serial number; '
                      'restart the player to use it', flush=True)
            return False
        seen = (device, identity)
        if self._drive_seen_once != seen:
            self._drive_seen_once = seen    # adopt at the next poll if it stays
            return False
        self._drive_seen_once = None
        try:
            if self.on_rebind is not None:
                self.on_rebind(device)      # power management and stream server
        except (OSError, RuntimeError, ValueError) as exc:
            print(f'[drive] new optical drive not adopted yet: {type(exc).__name__}: {exc}',
                  flush=True)
            return False
        self.identity = identity
        self.rebind_verified(device)
        print(f'[drive] optical drive appeared and was adopted: {device}', flush=True)
        return self._set_status(controller, DiscStatus(DiscMode.LOADING, device))

    def rebind_verified(self, device: str):
        """Only call after exact USB identity validation and safe idle checks."""
        self._forget_unreadable_toc_failures()
        self.device = device
        self._disconnected = False
        self._disconnect_error = None

    @property
    def is_disconnected(self) -> bool:
        """True from the moment the drive vanished until it is found again."""
        return self._disconnected

    def _mark_disconnected(self, controller, reason=None):
        if not self._disconnected:
            self._disconnect_error = reason
        self._disconnected = True
        return self._apply(controller, DiscStatus(
            DiscMode.NO_DRIVE, error=self._disconnect_error))

    @staticmethod
    def _set_status(controller, status):
        if controller.disc_status == status:
            return False
        controller.disc_status = status
        return True

    def _apply(self, controller, status):
        # Never leave an old track selection after removal or unknown media.
        self.loaded_toc = None
        self.loaded_cdtext = None
        if controller.state.track_numbers:
            controller.state = controller.state.disc_removed()
        return self._set_status(controller, status)
