"""ST7735S adapter for the display service: same interface as the other backends.

open/show/set_contrast/set_display/close(blank)/recover_once, as the display
service and its recovery budget use them. Drawing is landscape 160x128.
The LCD has no contrast control: the contrast setting (and automatic
brightness) dims the backlight instead, where [display] backlight_control
allows it (software or hardware PWM; see backlight.py).
"""
from sonoscdplayer.hardware.displays.st7735s import ST7735S, DisplayConfig, native_bytes


def st7735s_config(display_pins):
    """Driver settings from ``[display]`` (rotation 90 or 270 = landscape)."""
    return DisplayConfig(rotation=display_pins.rotation, color_order=display_pins.color_order)


class ST7735SBackend(ST7735S):
    """ST7735S with the runtime interface of the display service."""

    def __init__(self, transport, backlight, config=DisplayConfig(), *, brightness=255, **kwargs):
        super().__init__(transport, backlight, config, **kwargs)
        self.brightness = brightness

    def open(self, *, adopt_existing=False):
        """Initialize the panel; the backlight follows with the first picture."""
        super().open()
        self.backlight.set_brightness(self.brightness)

    def set_contrast(self, value):
        """The LCD has no contrast: dim the backlight (if it can be dimmed)."""
        if type(value) is not int or not 0 <= value <= 255:
            raise ValueError('contrast must be an integer 0..255')
        if not self.opened:
            raise RuntimeError('display not opened')
        self.brightness = value
        self.backlight.set_brightness(value)

    def set_display(self, is_on):
        """Standby: panel and backlight on or off; the picture is kept."""
        if not self.opened:
            raise RuntimeError('display not opened')
        if is_on:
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
        self.opened = False
        self.transport.close()
        self.backlight.release_lit()

    def recover_once(self, frame, *, contrast=None):
        """Reinitialize and redraw after a bus error (recovery budget)."""
        native_bytes(frame, self.config)  # reject a bad frame before any I/O
        super().close()
        super().open()
        self.show(frame)
