"""Conservative single-drive tray eject, serialized by the player-service worker.

No Sonos commands, no force, no implicit USB rebind. Never actuate during a
reader/stream, attached playback, or unverified drive. Remote group recovery
is independent of local tray operation.
"""
from __future__ import annotations

import fcntl
import os
import time
from pathlib import Path

from sonoscdplayer.drive.disc_startup import (CDS_DISC_OK, CDS_DRIVE_NOT_READY, CDS_TRAY_OPEN,
                                              drive_media_status)
from sonoscdplayer.drive.disc_state import DiscMode, DiscStatus
from sonoscdplayer.drive.disc_monitor import locally_idle_for_disc_io
from sonoscdplayer.drive.drive_lock import drive_lock
from sonoscdplayer.drive.usb_identity import usb_identity
from sonoscdplayer.player.state import Mode

# Linux include/uapi/linux/cdrom.h
CDROMEJECT = 0x5309
CDROM_LOCKDOOR = 0x5329

# A readable audio CD, or a disc that cannot be read or is still loading
# (e.g. a DVD put in by mistake): all of them must come out with EJECT.
EJECTABLE_DISC_MODES = frozenset((DiscMode.READY, DiscMode.UNREADABLE, DiscMode.LOADING))
# What the drive may report right before the tray opens (not: tray open).
EJECTABLE_MEDIA_CODES = {DiscMode.READY: (CDS_DISC_OK,),
                         DiscMode.UNREADABLE: (CDS_DISC_OK, CDS_DRIVE_NOT_READY),
                         DiscMode.LOADING: (CDS_DISC_OK, CDS_DRIVE_NOT_READY)}


def eject_tray(device):
    """Unlock then issue one CDROMEJECT, as in util-linux eject -r.

    The unlock must succeed before sending any eject command. No retry or
    automatic fallback is permitted; one operator action means one attempt.
    """
    file_descriptor = os.open(device, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        fcntl.ioctl(file_descriptor, CDROM_LOCKDOOR, 0)
        fcntl.ioctl(file_descriptor, CDROMEJECT)
    finally:
        os.close(file_descriptor)


def eject_verified_idle(controller, monitor, *, read_disc_identity=usb_identity,
                        lock=drive_lock, media=drive_media_status,
                        actuate=eject_tray, path_exists=None,
                        sleep=time.sleep):
    """Single attempt; every check is repeated inside the serialized worker.

    A successful ioctl is only command acceptance, NOT proof that the tray
    physically opened. Confirm TRAY_OPEN within a bounded observation window,
    without sending a second eject command. An unconfirmed outcome is rejected
    and retains the previous cached disc/track until the monitor observes it.
    """
    if monitor is None:
        raise RuntimeError('EJECT refused: drive monitor unavailable')
    disc = controller.disc_status
    disc_mode = disc.mode if disc is not None else None
    # An unreadable or loading disc leaves the player without tracks (NO_DISC).
    idle_modes = ((Mode.STOPPED, Mode.ERROR) if disc_mode == DiscMode.READY
                  else (Mode.STOPPED, Mode.ERROR, Mode.NO_DISC))
    if (controller.state.mode not in idle_modes
            or not locally_idle_for_disc_io(controller)):
        raise RuntimeError('EJECT refused: player is not fully idle')

    device = monitor.device
    if (monitor.is_disconnected or monitor.identity is None
            or disc_mode not in EJECTABLE_DISC_MODES
            or disc.device != device or controller.server.device != device
            or (disc_mode == DiscMode.READY and monitor.loaded_toc is None)):
        raise RuntimeError('EJECT refused: drive/disc state not verified')
    exists = path_exists if path_exists is not None else lambda p: Path(p).exists()
    if not exists(device) or read_disc_identity(device) != monitor.identity:
        raise RuntimeError('EJECT refused: drive identity mismatch')

    with lock(device, blocking=False) as acquired:
        if not acquired:
            raise RuntimeError('EJECT refused: optical drive busy')
        # Revalidate within the same device lock before touching the tray.
        if (controller.state.mode not in idle_modes
                or not locally_idle_for_disc_io(controller)
                or not exists(device) or read_disc_identity(device) != monitor.identity
                or media(device) not in EJECTABLE_MEDIA_CODES[disc_mode]):
            raise RuntimeError('EJECT refused: idle/drive verification changed')
        actuate(device)
        # The command may return before the mechanism finishes moving.
        # Keep the drive lock while observing: our motor keepalive/monitor
        # cannot race the eject operation. No actuation is repeated.
        opened = False
        for attempt in range(5):
            if attempt:
                sleep(0.5)
            if media(device) == CDS_TRAY_OPEN:
                opened = True
                break
        if not opened:
            raise RuntimeError('EJECT unconfirmed: tray did not report open; not retrying')

    # Only after physical tray-open confirmation invalidate old CD selection.
    controller.state = controller.state.disc_removed()
    controller.display_toc = None
    monitor.loaded_toc = None
    controller.disc_status = DiscStatus(DiscMode.EJECTED, device)
    return True
