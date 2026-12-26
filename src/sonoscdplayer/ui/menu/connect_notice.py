"""Read-only CONNECT preview notices driven by semantic input events.

NetworkManager actions and real status collection belong to network_setup and network_status.
The notice engine never sees hardware and does not perform network writes.
"""
from sonoscdplayer.ui.notices.notice import Notice
from sonoscdplayer.ui.notices.engine import NoticeEngine


class ConnectNoticeView:
    """Notices shown for the CONNECT button (status, settings hint, setup)."""
    def __init__(self):
        self.engine = NoticeEngine()
        self._ident = None

    def show(self, action, *, now):
        """Replace a CONNECT notice using monotonic seconds."""
        if action == 'status':
            notice = Notice('network.status_preview', duration_seconds=0, priority=20)
        elif action == 'settings_hint':
            notice = Notice('network.settings_hint', duration_seconds=0, priority=25,
                            dismissible=False)  # shown while the button is held
        elif action == 'settings':
            notice = Notice('network.settings_preview', duration_seconds=0, priority=30)
        elif action == 'setup_requested':
            notice = Notice('network.setup_requested', duration_seconds=0, priority=50)
        elif action.startswith('warning_') and action[8:] in ('1','2','3','4','5'):
            notice = Notice('network.setup_warning', severity='warning',
                            params={'seconds': int(action[8:])},
                            priority=80, duration_seconds=0, dismissible=False)
        else:
            return False
        if self._ident is not None:
            self.engine.clear(self._ident, now=now)
        self._ident = self.engine.post(notice, now=now)
        return True

    def post(self, notice, *, now):
        """Replace the current notice with any other UI notice."""
        if self._ident is not None:
            self.engine.clear(self._ident, now=now)
        self._ident = self.engine.post(notice, now=now)
        return True

    def current(self, *, now):
        """The notice to show now, or None."""
        return self.engine.presentation(now=now, base_screen=None).notice

    def confirm(self, *, now):
        """Dismiss the current notice (encoder press)."""
        if self.engine.confirm(now=now):
            self._ident = None
            return True
        return False

    def clear(self, *, now):
        """Remove all CONNECT notices."""
        if self._ident is None:
            return False
        result = self.engine.clear(self._ident, now=now)
        self._ident = None
        return result
