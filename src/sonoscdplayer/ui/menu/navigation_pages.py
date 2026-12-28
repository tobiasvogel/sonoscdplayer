"""Menu pages (main menu, settings, network status) on the 128x128 OLED."""
from PIL import Image

from sonoscdplayer.ui.renderers.oled_128 import Renderer
from sonoscdplayer.ui.renderers.theme import ssd1327_gray

from sonoscdplayer.ui.menu.menu_catalog import MAIN_ITEMS, NETWORK_ITEMS, SETTINGS_ITEMS  # noqa: F401


class NavigationRenderer(Renderer):
    """Draws the menu pages (main menu, settings, network) on the 128x128 OLED."""
    def menu_pixels(self, heading, items, focus, *, status, footer, gray=True):
        """Navigation page from translated texts: items are (key, label)."""
        theme = self.theme
        image = Image.new("RGB", (128, 128), theme.background)
        self.shell(image, heading)
        for slot, index in enumerate(self.menu_window(len(items), focus)):
            entry_key, label = items[index]
            marker = "<" if entry_key == "menu.back" else ">"
            self.menu_row(image, slot, label, selected=index == focus,
                          marker=marker)
        self.bottom(image, status=status, footer=footer)
        return ssd1327_gray(image) if gray else image

    def page(self, heading, items, focus, *, language="de"):
        """Navigation page from locale keys."""
        from sonoscdplayer.ui.i18n import Translator
        translate = Translator(language).translate
        return self.menu_pixels(translate(heading),
                                [(entry_key, translate(entry_key)) for entry_key in items],
                                focus, status=translate("status.local_only"),
                                footer=translate("footer.select"))

    def status_pixels(self, heading, fields, *, status, footer, gray=True):
        """Read-only label/value page from translated texts.

        Labels and values wider than the page run as a marquee (shared
        marquee clock) instead of being cut off, e.g. a long drive name on
        the About page.
        """
        theme = self.theme
        image = Image.new("RGB", (128, 128), theme.background)
        self.shell(image, heading)
        for index, (label, value) in enumerate(fields):
            y = 23 + index * 25
            self.text(image, (6, y), label, fill=theme.secondary, size=9,
                      width=116, height=11, scroll=True)
            self.text(image, (9, y + 11), value, fill=theme.primary, size=10,
                      bold=True, width=113, height=13, scroll=True)
        self.bottom(image, status=status, footer=footer)
        return ssd1327_gray(image) if gray else image

    def network_status(self, snapshot, *, language="de"):
        """Network status page from a NetworkStatus snapshot."""
        from sonoscdplayer.ui.i18n import Translator
        translate = Translator(language).translate
        fields = (
            ("network.ethernet", "network.state." + snapshot.ethernet),
            ("network.wifi", "network.state." + snapshot.wifi),
            ("network.preferred", "network.preferred." + snapshot.preferred),
        )
        return self.status_pixels(
            translate("network.status"),
            [(translate(key), translate(value)) for key, value in fields],
            status=translate("network.readonly"), footer=translate("footer.select"))
