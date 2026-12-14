"""ST7735S adapter for the display service: same interface as the other backends.

open/show/set_contrast/set_display/close(blank)/recover_once, as the display
service and its recovery budget use them. Drawing is landscape 160x128.
The backlight is switched on and off only; dimming is not supported yet, so
the contrast setting (and automatic brightness) has no effect on this panel.
"""
from sonoscdplayer.hardware.displays.st7735s import ST7735S, DisplayConfig, native_bytes


def st7735s_config(display_pins):
    """Driver settings from ``[display]`` (rotation 90 or 270 = landscape)."""
    return DisplayConfig(rotation=display_pins.rotation, color_order=display_pins.color_order)


class ST7735SBackend(ST7735S):
    """ST7735S with the runtime interface of the display service."""

    def open(self, *, adopt_existing=False):
        """Initialize the panel; the backlight follows with the first picture."""
        super().open()

    def set_contrast(self, value):
        """Accepted for the common interface; the LCD has no contrast control."""
        if type(value) is not int or not 0 <= value <= 255:
            raise ValueError('contrast must be an integer 0..255')
        if not self.opened:
            raise RuntimeError('display not opened')

    def set_display(self, on):
        """Standby: panel and backlight on or off; the picture is kept."""
        if not self.opened:
            raise RuntimeError('display not opened')
        if on:
            self._cmd(0x29)
            self.backlight.set(True)
        else:
            self.backlight.set(False)
            self._cmd(0x28)

    def close(self, *, blank=True):
        """Release the bus; ``blank=False`` leaves picture and backlight on."""
        if blank:
            super().close()
            return
        # The backlight pin keeps its level after the process ends.
        self.opened = False
        self.transport.close()

    def recover_once(self, frame, *, contrast=None):
        """Reinitialize and redraw after a bus error (recovery budget)."""
        native_bytes(frame, self.config)  # reject a bad frame before any I/O
        super().close()
        super().open()
        self.show(frame)
