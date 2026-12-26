"""Display-independent screen builders.

Each function turns controller state into a translated SemanticScreen. They
read state only: no input handling, no player commands, no pixels. Every
display type (SSD1327 today, character LCDs later) draws from these.
"""
from __future__ import annotations

from sonoscdplayer.ui.i18n import Translator
from sonoscdplayer.ui.menu.menu_catalog import POWER_ITEMS, navigation_page
from sonoscdplayer.ui.notices.notice import Notice
from sonoscdplayer.ui.screens.semantic_screen import ScreenItem, SemanticScreen, screen_from_notice

SYSTEM_SCREEN_KEYS = {
    "transition": "system.shutting_down",
    "wait": "system.shutting_down",
    "reboot": "system.restarting",
    "final": "system.please_wait",
    "safe": "system.safe_to_unplug",
    "start": "system.starting",
}


def navigation_screen(section: str, focus: int, *, language: str = "de") -> SemanticScreen:
    """One of the catalog pages (main, network, settings)."""
    heading, item_keys = navigation_page(section)
    if type(focus) is not int or not 0 <= focus < len(item_keys):
        raise ValueError("focus outside navigation menu")
    translate = Translator(language).translate
    return SemanticScreen(
        "menu", heading=translate(heading), screen_name="navigation",
        items=tuple(ScreenItem(key=entry_key, label=translate(entry_key), focused=i == focus,
                               intent=entry_key)
                    for i, entry_key in enumerate(item_keys)),
        status=translate("status.local_only"), footer=translate("footer.select"))


def speaker_selection_screen(state, *, language: str = "de",
                             searching: bool = False) -> SemanticScreen:
    """Speaker list including Apply and Back, as MultiSelection holds it."""
    from sonoscdplayer.ui.menu.speakers.multi_target import MultiSelection
    if not isinstance(state, MultiSelection):
        raise TypeError("expected MultiSelection")
    translate = Translator(language).translate
    targets = state.topology.targets
    items = [
        ScreenItem(key=speaker_choice.key, label=speaker_choice.label,
                   selected=speaker_choice.key in state.draft, focused=i == state.focus,
                   intent="toggle_target")
        for i, speaker_choice in enumerate(targets)
    ]
    item_count = len(items)
    items.extend((
        ScreenItem(key="menu.review", label=translate("menu.review"),
                   focused=state.focus == item_count,
                   enabled=not state.topology.error and bool(state.draft),
                   intent="review_target"),
        ScreenItem(key="menu.back", label=translate("menu.back"),
                   focused=state.focus >= item_count + 1, intent="back"),
    ))
    if state.notice:
        status = translate(state.notice)
    else:
        status = translate("status.incomplete" if state.topology.error else "status.no_changes")
    placeholder = ""
    if not targets:
        placeholder = translate("status.scan_running" if searching else "status.no_targets")
    return SemanticScreen(
        "menu", heading=translate("menu.targets"), items=tuple(items), screen_name="targets",
        subheading=translate("status.targets", selected=len(state.draft), total=item_count),
        placeholder=placeholder, status=status, footer=translate("footer.mark"))


def power_menu_screen(focus: int, *, notice: str = "",
                      language: str = "de") -> SemanticScreen:
    """POWER overlay contents only; no POWER action or confirmation here."""
    if type(focus) is not int or not 0 <= focus < len(POWER_ITEMS):
        raise ValueError("invalid power focus")
    translate = Translator(language).translate
    return SemanticScreen(
        "menu", heading=translate("menu.power"), screen_name="power",
        items=tuple(ScreenItem(entry_key, translate(entry_key), focused=i == focus, intent=entry_key)
                    for i, entry_key in enumerate(POWER_ITEMS)),
        status=translate(notice or "status.power_choose"), footer=translate("footer.select"))


def language_menu_screen(languages: tuple[str, ...], focus: int,
                         *, language: str = "de") -> SemanticScreen:
    """Existing language-picker state, not an independent picker."""
    translator = Translator(language)
    if not isinstance(languages, tuple) or not languages or (
            type(focus) is not int or not 0 <= focus < len(languages)):
        raise ValueError("invalid language picker")
    return SemanticScreen(
        "menu", heading=translator.translate("menu.language"), screen_name="language",
        items=tuple(ScreenItem(key=code, label=translator.language_name(code),
                               focused=i == focus, selected=code == translator.language,
                               intent="choose_language")
                    for i, code in enumerate(languages)),
        status=translator.translate("status.local_only"),
        footer=translator.translate("footer.confirm"))


def network_status_screen(snapshot, *, language: str = "de") -> SemanticScreen:
    """Read-only network status."""
    from sonoscdplayer.ui.menu.network_status import NetworkStatus
    if not isinstance(snapshot, NetworkStatus):
        raise TypeError("expected NetworkStatus")
    translate = Translator(language).translate
    pairs = (
        ("network.ethernet", "network.state." + snapshot.ethernet),
        ("network.wifi", "network.state." + snapshot.wifi),
        ("network.preferred", "network.preferred." + snapshot.preferred),
    )
    return SemanticScreen(
        "idle", heading=translate("network.status"), screen_name="network_status",
        items=tuple(ScreenItem(label_key, translate(label_key), value=translate(state_key))
                    for label_key, state_key in pairs),
        status=translate("network.readonly"), footer=translate("footer.select"))


ABOUT_ROWS_PER_PAGE = 3


def about_screen(facts, page: int = 0, *, language: str = "de") -> SemanticScreen:
    """Settings > About: the short support selection, three rows per page.

    ``facts`` from support_info.collect(); None while it is being read.
    """
    from sonoscdplayer.system.support_info import display_rows
    translate = Translator(language).translate
    if not facts:
        rows = [(translate("about.version"), "…")]
    else:
        try:
            rows = display_rows(facts, translate)
        except (KeyError, TypeError, ValueError):
            rows = [(translate("about.version"), "—")]
    pages = max(1, -(-len(rows) // ABOUT_ROWS_PER_PAGE))
    page = page % pages
    visible = rows[page * ABOUT_ROWS_PER_PAGE:(page + 1) * ABOUT_ROWS_PER_PAGE]
    return SemanticScreen(
        "idle", heading=translate("about.title"), screen_name="about",
        items=tuple(ScreenItem(f"about.{index}", label, value=value)
                    for index, (label, value) in enumerate(visible)),
        status=translate("about.page", page=page + 1, pages=pages),
        footer=translate("footer.turn_press"))


def volume_screen(level: int, *, language: str = "de") -> SemanticScreen:
    """Short volume overlay."""
    if type(level) is not int or not 0 <= level <= 100:
        raise ValueError("volume must be an integer from 0 to 100")
    return SemanticScreen("idle", screen_name="volume", items=(
        ScreenItem("volume", Translator(language).translate("menu.volume"), value=str(level)),))


def notice_screen(notice: Notice, *, language: str = "de",
                  dismissable: bool = False) -> SemanticScreen:
    """A notice; ``footer`` tells how to close it when it stays up."""
    screen = screen_from_notice(notice, language=language)
    if not dismissable:
        return screen
    return SemanticScreen("notice", message=screen.message, severity=screen.severity,
                          screen_name="notice",
                          footer=Translator(language).translate("notice.dismiss_hint"))


def system_screen(name: str, *, language: str = "de") -> SemanticScreen:
    """Shutdown/restart/start screens."""
    try:
        screen_text_key = SYSTEM_SCREEN_KEYS[name]
    except KeyError as exc:
        raise ValueError("unknown shutdown screen") from exc
    return SemanticScreen("notice", message=Translator(language).translate(screen_text_key),
                          severity="info", screen_name="system")


def with_feedback(screen: SemanticScreen, notice: Notice, *,
                  language: str = "de") -> SemanticScreen:
    """Attach short feedback to a menu (shown full-screen on small displays)."""
    from dataclasses import replace
    feedback = screen_from_notice(notice, language=language)
    return replace(screen, message=feedback.message, severity=feedback.severity)
