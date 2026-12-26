"""SH1107 adapter for the display service: same interface as the other backends.

open/show/set_contrast/set_display/close(blank)/recover_once, as the display
service and its recovery budget use them. Drawing is landscape 128x64.
"""
from sonoscdplayer.hardware.displays.sh1107 import SH1107, DisplayConfig, native_bytes


def sh1107_config(display_pins):
    """Driver settings from ``[display]`` (rotation 90 or 270 = landscape)."""
    return DisplayConfig(rotation=display_pins.rotation, contrast=display_pins.contrast)


class SH1107Backend(SH1107):
    """SH1107 with the runtime interface of the display service."""

    def open(self, *, adopt_existing=False):
        """Initialize the panel. There is no boot picture to adopt yet."""
        super().open()

    def set_display(self, is_on):
        """Standby: panel on or off; the picture in its memory is kept."""
        if not self.opened:
            raise RuntimeError('display not opened')
        self._cmd(0xAF if is_on else 0xAE)

    def close(self, *, blank=True):
        """Release the bus; ``blank=False`` leaves the last picture on the panel."""
        if blank:
            super().close()
            return
        self.opened = False
        self.transport.close()

    def recover_once(self, frame, *, contrast=None):
        """Reinitialize and redraw after a bus error (recovery budget)."""
        native_bytes(frame, self.config)  # reject a bad frame before any I/O
        super().close()
        super().open()
        if contrast is not None:
            self.set_contrast(contrast)
        self.show(frame)
