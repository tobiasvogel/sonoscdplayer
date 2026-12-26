"""Read-only semantic ST7735S preview of the existing Wi-Fi entry controller.

Never calls WifiEntryController.event/sync, Session methods or network APIs.
Only the character under the encoder cursor is shown in password mode;
previously entered password characters are masked.
"""
from __future__ import annotations

from sonoscdplayer.network_setup.session import SetupSnapshot
from sonoscdplayer.ui.i18n import Translator
from sonoscdplayer.ui.menu.wifi_entry import RESCAN, HIDDEN, BACK
from sonoscdplayer.ui.menu.text_input import DONE, DELETE, CANCEL
from sonoscdplayer.ui.screens.semantic_screen import ScreenItem, SemanticScreen


def wifi_entry_screen(controller, snapshot, *, language='de'):
    """Project a currently active manual Wi-Fi screen, or return None.

    A missing/inconsistent controller must not be presented as a working
    chooser. The caller retains external screen ownership in that case.
    """
    if not isinstance(snapshot, SetupSnapshot):
        return None
    translate = Translator(language).translate
    if snapshot.state == 'scanning' and snapshot.manual:
        return SemanticScreen('notice', screen_name='wifi_manual',
                              message=translate('netsetup.scanning'),
                              severity='info')
    if snapshot.state != 'choosing' or controller is None:
        return None
    mode = getattr(controller, 'mode', None)
    if mode == 'list':
        entries = controller.items(snapshot)
        focus = getattr(controller, 'focus', None)
        if type(focus) is not int or not 0 <= focus < len(entries):
            return None
        rows = []
        for index, entry in enumerate(entries):
            if entry is RESCAN:
                label = translate('netsetup.rescan')
            elif entry is HIDDEN:
                label = translate('netsetup.hidden')
            elif entry is BACK:
                label = translate('netsetup.back_hotspot')
            else:
                label = getattr(entry, 'ssid', None)
                if not isinstance(label, str) or not label:
                    return None
                if getattr(entry, 'secure', False):
                    label += '  [*]'
                elif entry.ssid in snapshot.saved:
                    label += '  [' + translate('netsetup.kind.saved') + ']'
            rows.append(ScreenItem(f'wifi:{index}', label, focused=index == focus,
                                   intent='wifi_preview_only'))
        return SemanticScreen('menu', heading=translate('netsetup.choose'),
                              screen_name='wifi_manual', items=tuple(rows),
                              status=translate('footer.select'))
    if mode not in ('ssid', 'password'):
        return None
    entry = getattr(controller, 'entry', None)
    if entry is None or not isinstance(getattr(entry, 'text', None), str):
        return None
    cursor = getattr(entry, 'current', None)
    action_labels = {
        DONE: translate('textinput.done'),
        DELETE: translate('textinput.delete'),
        CANCEL: translate('textinput.cancel'),
    }
    if not isinstance(cursor, str):
        return None
    selection = action_labels.get(cursor, cursor)
    if cursor not in action_labels and (len(cursor) != 1 or not cursor.isprintable()):
        return None
    secret = mode == 'password'
    typed = '*' * len(entry.text) if secret else entry.text
    title = translate('netsetup.password_title' if secret else 'netsetup.ssid_title')
    rows = (
        ScreenItem('wifi:value', translate('textinput.input') + ': ' + (typed or '—'),
                   value=typed),
        ScreenItem('wifi:cursor', selection, focused=True, intent='wifi_preview_only'),
    )
    # Do not copy entry.error parameters or password data to status/messages.
    status = translate('textinput.check') if entry.error else translate('textinput.footer')
    return SemanticScreen('menu', heading=title, screen_name='wifi_manual', items=rows,
                          subheading=getattr(controller, 'network_ssid', '') if secret else '',
                          status=status)
