"""Explicit controller registry for the display service and artifact builders.

Only backends contain controller-specific construction and current commands.
Configuration selects a registry entry; no hardware is imported or opened here.

``layout`` names how the screens are drawn:
  square_128         the 128x128 Modern Hi-Fi renderers (SSD1327, SSD1351)
  compact_128x64     semantic screens on a monochrome 128x64 panel (SH1107)
  landscape_160x128  semantic screens on a color 160x128 panel (ST7735S)
  round_240          semantic screens on a round color 240x240 panel (GC9A01)
  character_16x2     semantic screens as text on a 16x2 character LCD (HD44780)
  character_20x4     semantic screens as text on a 20x4 character LCD (HD44780)
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class BackendSpec:
    """Construction and output capabilities of one explicitly registered backend."""
    controller: str
    pixel_format: str
    color: bool
    factory: object
    rotates: bool = False
    layout: str = 'square_128'
    # Rotations that give the size the layout is drawn for.
    allowed_rotations: tuple = (0, 90, 180, 270)
    # The panel's light is a separate GPIO pin ([display] backlight_pin).
    needs_backlight_pin: bool = False
    # A firmware boot splash can be built for it (tools/build_display_splash.py).
    boot_splash: bool = True
    # Shutdown screen programs exist for it (src/native/shutdown/backends).
    shutdown_screens: bool = True
    # How it is connected: spi (SPI0/CE0 with DC and RESET) or i2c.
    interface: str = 'spi'

    def create(self, config, *, gpio_warnings=False):
        """Construct a driver without opening display hardware."""
        return self.factory(config, gpio_warnings=gpio_warnings)


def _spi_transport(config, gpio_warnings):
    from sonoscdplayer.hardware.displays.transport import SPIConfig, SPITransport
    return SPITransport(SPIConfig(bus=config.spi_bus, device=config.spi_device,
                                  dc_pin=config.dc_pin, rst_pin=config.rst_pin,
                                  spi_hz=config.spi_hz), gpio_warnings=gpio_warnings)


def _ssd1327(config, *, gpio_warnings):
    from sonoscdplayer.hardware.displays.ssd1327 import SSD1327, DisplayConfig
    return SSD1327(DisplayConfig(bus=config.spi_bus, device=config.spi_device,
        dc_pin=config.dc_pin, rst_pin=config.rst_pin,
        spi_hz=config.spi_hz, contrast=config.contrast), gpio_warnings=gpio_warnings)


def _ssd1351(config, *, gpio_warnings):
    from sonoscdplayer.hardware.displays.ssd1351 import DisplayConfig
    from sonoscdplayer.hardware.displays.ssd1351_backend import SSD1351Backend, master_current
    return SSD1351Backend(_spi_transport(config, gpio_warnings),
        DisplayConfig(rotation=config.rotation, color_order=config.color_order,
                      brightness=master_current(config.contrast)))


def _sh1107(config, *, gpio_warnings):
    from sonoscdplayer.hardware.displays.sh1107_backend import SH1107Backend, sh1107_config
    return SH1107Backend(_spi_transport(config, gpio_warnings), sh1107_config(config))


def _st7735s(config, *, gpio_warnings):
    from sonoscdplayer.hardware.displays.backlight import backlight_for
    from sonoscdplayer.hardware.displays.st7735s_backend import ST7735SBackend, st7735s_config
    backlight = backlight_for(config.backlight_pin, config.backlight_control,
                              gpio_warnings=gpio_warnings)
    return ST7735SBackend(_spi_transport(config, gpio_warnings), backlight,
                          st7735s_config(config), brightness=config.contrast)


def _gc9a01(config, *, gpio_warnings):
    from sonoscdplayer.hardware.displays.backlight import backlight_for
    from sonoscdplayer.hardware.displays.gc9a01 import GC9A01, gc9a01_config
    backlight = backlight_for(config.backlight_pin, config.backlight_control,
                              gpio_warnings=gpio_warnings)
    return GC9A01(_spi_transport(config, gpio_warnings), backlight, gc9a01_config(config),
                  brightness=config.contrast)


def _hd44780(size):
    def create(config, *, gpio_warnings):
        from sonoscdplayer.hardware.displays.hd44780 import HD44780, I2CDevice, hd44780_config
        lcd = hd44780_config(config, size)
        return HD44780(I2CDevice(lcd.bus, lcd.address), lcd, backlight_on=config.contrast > 0)
    return create


BACKENDS = {
    'ssd1327': BackendSpec('ssd1327', 'gray4-packed', False, _ssd1327, allowed_rotations=(0,)),
    'ssd1351': BackendSpec('ssd1351', 'rgb565', True, _ssd1351, rotates=True),
    # Both are drawn in landscape: rotation 90 or 270 depending on how the
    # module is mounted.
    'sh1107': BackendSpec('sh1107', 'mono1-vlsb', False, _sh1107, rotates=True,
                          layout='compact_128x64', allowed_rotations=(90, 270)),
    'st7735s': BackendSpec('st7735s', 'rgb565', True, _st7735s, rotates=True,
                           layout='landscape_160x128', allowed_rotations=(90, 270),
                           # The ST7735S needs pauses during its setup and
                           # its backlight pin is SPI MISO: no splash yet.
                           needs_backlight_pin=True, boot_splash=False),
    # Round panel: rotation turns the picture (for how the module is mounted).
    'gc9a01': BackendSpec('gc9a01', 'rgb565', True, _gc9a01, rotates=True,
                          layout='round_240', needs_backlight_pin=True, boot_splash=False),
    # Character LCDs on a PCF8574 I2C backpack: text only, no boot splash.
    'hd44780_16x2': BackendSpec('hd44780_16x2', 'hd44780-text', False, _hd44780('16x2'),
                                layout='character_16x2', allowed_rotations=(0,),
                                boot_splash=False, interface='i2c'),
    'hd44780_20x4': BackendSpec('hd44780_20x4', 'hd44780-text', False, _hd44780('20x4'),
                                layout='character_20x4', allowed_rotations=(0,),
                                boot_splash=False, interface='i2c'),
}


def backend_for(controller):
    """Resolve a supported controller name, rejecting unregistered backends."""
    try:
        return BACKENDS[controller]
    except (KeyError, TypeError):
        raise ValueError('Unsupported display controller (supported: '
                         + ', '.join(BACKENDS) + ')') from None
