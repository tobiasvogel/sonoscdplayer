"""Driver for the Waveshare 1.28" round LCD (SKU 19192): GC9A01, 240x240, RGB565.

Bus and backlight are injected, as for the ST7735S; no hardware imports or
player access here. Rotation is done in software (the controller's memory
access setting stays fixed). The class has the full interface of the
display service: open, show, set_contrast (dims the backlight), set_display
(standby), close(blank) and recover_once.

The initialization is the controller vendor's register sequence as used by
common open-source GC9A01 drivers; it must be confirmed on the physical
module (docs/GC9A01.md).
"""
from __future__ import annotations

from dataclasses import dataclass
import time

from sonoscdplayer.hardware.displays import rgb565
from sonoscdplayer.ui.displays.capabilities import DisplayCapabilities

SIZE = 240
FRAME_BYTES = SIZE * SIZE * 2

# Vendor register setup (undocumented "inter registers", power, gamma),
# sent after the reset and before sleep-out. Values are register facts.
VENDOR_SETUP = (
    (0xEF, ()), (0xEB, (0x14,)), (0xFE, ()), (0xEF, ()), (0xEB, (0x14,)),
    (0x84, (0x40,)), (0x85, (0xFF,)), (0x86, (0xFF,)), (0x87, (0xFF,)),
    (0x88, (0x0A,)), (0x89, (0x21,)), (0x8A, (0x00,)), (0x8B, (0x80,)),
    (0x8C, (0x01,)), (0x8D, (0x01,)), (0x8E, (0xFF,)), (0x8F, (0xFF,)),
    (0xB6, (0x00, 0x20)),
    (0x3A, (0x05,)),                       # 16-bit RGB565 input
    (0x90, (0x08, 0x08, 0x08, 0x08)), (0xBD, (0x06,)), (0xBC, (0x00,)),
    (0xFF, (0x60, 0x01, 0x04)),
    (0xC3, (0x13,)), (0xC4, (0x13,)), (0xC9, (0x22,)), (0xBE, (0x11,)),
    (0xE1, (0x10, 0x0E)), (0xDF, (0x21, 0x0C, 0x02)),
    (0xF0, (0x45, 0x09, 0x08, 0x08, 0x26, 0x2A)),
    (0xF1, (0x43, 0x70, 0x72, 0x36, 0x37, 0x6F)),
    (0xF2, (0x45, 0x09, 0x08, 0x08, 0x26, 0x2A)),
    (0xF3, (0x43, 0x70, 0x72, 0x36, 0x37, 0x6F)),
    (0xED, (0x1B, 0x0B)), (0xAE, (0x77,)), (0xCD, (0x63,)),
    (0x70, (0x07, 0x07, 0x04, 0x0E, 0x0F, 0x09, 0x07, 0x08, 0x03)),
    (0xE8, (0x34,)),
    (0x62, (0x18, 0x0D, 0x71, 0xED, 0x70, 0x70, 0x18, 0x0F, 0x71, 0xEF, 0x70, 0x70)),
    (0x63, (0x18, 0x11, 0x71, 0xF1, 0x70, 0x70, 0x18, 0x13, 0x71, 0xF3, 0x70, 0x70)),
    (0x64, (0x28, 0x29, 0xF1, 0x01, 0xF1, 0x00, 0x07)),
    (0x66, (0x3C, 0x00, 0xCD, 0x67, 0x45, 0x45, 0x10, 0x00, 0x00, 0x00)),
    (0x67, (0x00, 0x3C, 0x00, 0x00, 0x00, 0x01, 0x54, 0x10, 0x32, 0x98)),
    (0x74, (0x10, 0x85, 0x80, 0x00, 0x00, 0x4E, 0x00)),
    (0x98, (0x3E, 0x07)),
    (0x35, ()),                            # tearing effect line on
    (0x21, ()),                            # display inversion on (IPS panel)
)


@dataclass(frozen=True)
class DisplayConfig:
    """Rotation and color order of the GC9A01."""
    rotation: int = 0
    color_order: str = 'rgb'

    def __post_init__(self):
        if type(self.rotation) is not int or self.rotation not in (0, 90, 180, 270):
            raise ValueError('rotation must be 0, 90, 180 or 270')
        if self.color_order not in ('rgb', 'bgr'):
            raise ValueError('color order must be rgb or bgr')

    @property
    def size(self):
        """Width and height of the canvas in pixels (240, 240)."""
        return (SIZE, SIZE)

    @property
    def memory_access(self):
        """MADCTL: the module's panel takes BGR order for our RGB565 bytes."""
        return 0x08 if self.color_order == 'rgb' else 0x00

    @property
    def capabilities(self):
        """What the renderers may draw on this display (240x240 RGB565 graphic)."""
        return DisplayCapabilities(kind='graphic', width=SIZE, height=SIZE,
                                   pixel_format='rgb565')


def gc9a01_config(display_pins):
    """Driver settings from ``[display]``."""
    return DisplayConfig(rotation=display_pins.rotation, color_order=display_pins.color_order)


def image_to_frame(image, config=DisplayConfig()):
    """Canonical RGB565 frame of a 240x240 image."""
    return rgb565.image_to_frame(image, config.size)


def native_bytes(frame, config=DisplayConfig()):
    """RGB565 bytes in the panel's own orientation."""
    return rgb565.native_bytes(frame, native_size=(SIZE, SIZE), rotation=config.rotation)


class GC9A01:
    """GC9A01 round LCD over SPI, with a dimmable backlight."""

    def __init__(self, transport, backlight, config=DisplayConfig(), *, brightness=255,
                 sleep=time.sleep):
        self.transport = transport
        self.backlight = backlight
        self.config = config
        self.capabilities = config.capabilities
        self.brightness = brightness
        self.sleep = sleep
        self.opened = False

    def _cmd(self, command, parameters=()):
        # Parameters use DC HIGH, like the ST7735S.
        self.transport.command(bytes([command]))
        if parameters:
            self.transport.data(bytes(parameters))

    def _show_native(self, frame_bytes):
        last = (SIZE - 1).to_bytes(2, 'big')
        self._cmd(0x2A, b'\x00\x00' + last)
        self._cmd(0x2B, b'\x00\x00' + last)
        self._cmd(0x2C)
        self.transport.data(frame_bytes)

    def open(self, *, adopt_existing=False):
        """Reset and initialize; the backlight follows with the first picture."""
        if self.opened:
            return
        try:
            self.transport.open()
            self.backlight.open()
            self.backlight.set_brightness(self.brightness)
            self.transport.reset()
            self.sleep(.12)
            for command, parameters in VENDOR_SETUP:
                self._cmd(command, parameters)
            self._cmd(0x36, (self.config.memory_access,))
            self._cmd(0x11)                # sleep out
            self.sleep(.12)
            self._show_native(bytes(FRAME_BYTES))
            self._cmd(0x29)                # display on
            self.sleep(.02)
            self.opened = True
        except BaseException:
            try:
                self.close()
            except Exception:
                pass
            raise

    def show(self, frame):
        """Show an RGB565 frame from ``image_to_frame``; backlight on."""
        if not self.opened:
            raise RuntimeError('display not opened')
        frame_bytes = native_bytes(frame, self.config)  # validate before any bus I/O
        self._show_native(frame_bytes)
        self.backlight.set(True)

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
        """Release bus and backlight; ``blank=False`` keeps picture and light."""
        if not blank:
            self.opened = False
            self.transport.close()
            self.backlight.release_lit()
            return
        try:
            self.backlight.close()
        finally:
            try:
                if self.opened:
                    self._cmd(0x28)
                    self._cmd(0x10)        # sleep in
                    self.sleep(.12)
            finally:
                self.opened = False
                self.transport.close()

    def recover_once(self, frame, *, contrast=None):
        """Reinitialize and redraw after a bus error (recovery budget)."""
        native_bytes(frame, self.config)
        self.close()
        self.open()
        if contrast is not None:
            self.set_contrast(contrast)
        self.show(frame)
