"""Draw a SemanticScreen on the 128x128 SSD1327 OLED.

InteractiveMenu.semantic_screen() decides WHAT is shown (and in which order
overlays win); this module only decides HOW it looks on this display. The
widgets are the existing Modern Hi-Fi ones, so the pixels do not change.
"""
from __future__ import annotations

from sonoscdplayer.ui.screens.semantic_screen import SemanticScreen

_TARGET_MARKS = {"review_target": ">", "back": "<"}


def _focus(screen: SemanticScreen) -> int:
    for index, screen_item in enumerate(screen.items):
        if screen_item.focused:
            return index
    raise ValueError("menu needs a focused item")


def render_screen(screen: SemanticScreen, *, renderer, navigation_renderer=None,
                  notice_renderer=None, gray: bool = True):
    """Pixels for one semantic screen.

    ``renderer`` is the MultiRenderer of the menu; the navigation and notice
    renderers are created on demand when not given.
    """
    if not isinstance(screen, SemanticScreen):
        raise TypeError("expected SemanticScreen")
    screen_name = screen.screen_name
    if screen_name == "navigation":
        from sonoscdplayer.ui.menu.navigation_pages import NavigationRenderer
        nav = navigation_renderer or NavigationRenderer(language=renderer.translator.language,
            use_antialiasing=renderer.use_antialiasing)
        return nav.menu_pixels(screen.heading,
                               [(screen_item.key, screen_item.label)
                                for screen_item in screen.items],
                               _focus(screen), status=screen.status, footer=screen.footer,
                               **({} if gray else {'gray': False}))
    if screen_name in ("network_status", "about"):
        from sonoscdplayer.ui.menu.navigation_pages import NavigationRenderer
        nav = navigation_renderer or NavigationRenderer(language=renderer.translator.language,
            use_antialiasing=renderer.use_antialiasing)
        return nav.status_pixels(screen.heading,
                                 [(screen_item.label, screen_item.value or "")
                                  for screen_item in screen.items],
                                 status=screen.status, footer=screen.footer,
                                 **({} if gray else {'gray': False}))
    if screen_name == "targets":
        marks = [_TARGET_MARKS.get(screen_item.intent) or ("✓" if screen_item.selected else "□")
                 for screen_item in screen.items]
        return renderer.multi_pixels(
            screen.heading, screen.subheading, [screen_item.label for screen_item in screen.items],
            marks, _focus(screen), placeholder=screen.placeholder,
            status=screen.status, footer=screen.footer, gray=gray)
    if screen_name == "power":
        return renderer.power_pixels(screen.heading,
                                     [screen_item.label for screen_item in screen.items],
                                     _focus(screen), status=screen.status,
                                     footer=screen.footer, gray=gray)
    if screen_name == "language":
        return renderer.language_pixels(screen.heading,
                                        [screen_item.label for screen_item in screen.items],
                                        _focus(screen), status=screen.status,
                                        footer=screen.footer)
    if screen_name == "volume":
        return renderer.render_volume(int(screen.items[0].value), gray=gray)
    if screen_name == "notice":
        from sonoscdplayer.ui.notices.render import NoticeRenderer
        notices = notice_renderer or NoticeRenderer(use_antialiasing=renderer.use_antialiasing)
        return notices.render_text(screen.message, screen.severity, grayscale=gray,
                                   hint=screen.footer)
    raise ValueError(f"no OLED widget for screen {screen_name!r}")


def graphic_frame_from_menu(menu, *, now: float, gray=True):
    """The OLED image of an InteractiveMenu (shutdown screens excluded).

    WLAN setup still has its own renderer; an inactive menu without
    overlay shows the speaker list, as before.
    """
    screen = menu.semantic_screen(now=now)
    if screen is not None:
        return render_screen(screen, renderer=menu.renderer,
                             navigation_renderer=menu._navigation_renderer,
                             notice_renderer=menu._connect_renderer, gray=gray)
    setup = menu.netsetup_snapshot()
    if setup is not None and not menu.power_menu:
        return menu.wifi_entry.frame(menu.renderer, setup, now=now, gray=gray)
    return menu.renderer.render_multi(menu.state, gray=gray, searching=menu.searching())
