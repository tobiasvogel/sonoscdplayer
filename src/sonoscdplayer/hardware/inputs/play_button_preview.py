"""Opt-in, read-only GPIO preview of the selected-target PLAY/PAUSE policy.

Only status/get-target RPCs are sent. Never sends transport commands, never
retries, never exposes device UIDs, and never blocks the GPIO sampling loop.
"""
import threading

from sonoscdplayer.hardware.inputs.play_button_policy import plan_playpause
from sonoscdplayer.system.player_socket import request_player


REPLY_LIMIT_BYTES = 16384


def read_snapshot(socket_path, command, *, timeout=1.0):
    """Read exactly one response to one approved read-only command."""
    if command not in ('status', 'get-target'):
        raise ValueError('preview reader only permits status/get-target')
    return request_player({'command': command}, socket_path=socket_path,
                          timeout_seconds=timeout, max_reply_bytes=REPLY_LIMIT_BYTES)


class SelectedPlaybackTargetPreview:
    """One in-flight inspection; noisy/rapid presses are dropped, not queued."""

    def __init__(self, socket_path, *, read_player_reply=read_snapshot, report=print):
        self.socket_path = socket_path
        self.read_player_reply = read_player_reply
        self.report = report
        self._lock = threading.Lock()
        self._busy = False

    def submit(self):
        """Log what a PLAY/PAUSE press would do, without sending it."""
        with self._lock:
            if self._busy:
                return False
            self._busy = True

        def perform():
            try:
                status = self.read_player_reply(self.socket_path, 'status')
                selection = self.read_player_reply(self.socket_path, 'get-target')
                command = plan_playpause(status, selection)
                self.report('selected-target preview: ' +
                            (command if command else 'blocked'))
            except Exception:
                self.report('selected-target preview: unavailable')
            finally:
                with self._lock:
                    self._busy = False

        try:
            threading.Thread(target=perform, name='selected-target-preview',
                             daemon=True).start()
        except Exception:
            with self._lock:
                self._busy = False
            raise
        return True
