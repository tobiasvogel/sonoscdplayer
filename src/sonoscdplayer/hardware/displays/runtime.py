"""Explicit controller registry for the display service and artifact builders.

Only backends contain controller-specific construction and current commands.
Configuration selects a registry entry; no hardware is imported or opened here.

``layout`` names how the screens are drawn:
  square_128         the 128x128 Modern Hi-Fi renderers (SSD1327, SSD1351)
  compact_128x64     semantic screens on a monochrome 128x64 panel (SH1107)
  landscape_160x128  semantic screens on a color 160x128 panel (ST7735S)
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
    # Firmware boot splash and shutdown screen programs exist for it.
    system_screens: bool = True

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
    from sonoscdplayer.hardware.displays.backlight import BacklightConfig, GPIOBacklight
    from sonoscdplayer.hardware.displays.st7735s_backend import ST7735SBackend, st7735s_config
    backlight = GPIOBacklight(BacklightConfig(config.backlight_pin,
                                              spi_miso_released=config.backlight_pin == 9),
                              gpio_warnings=gpio_warnings)
    return ST7735SBackend(_spi_transport(config, gpio_warnings), backlight,
                          st7735s_config(config))


BACKENDS = {
    'ssd1327': BackendSpec('ssd1327', 'gray4-packed', False, _ssd1327, allowed_rotations=(0,)),
    'ssd1351': BackendSpec('ssd1351', 'rgb565', True, _ssd1351, rotates=True),
    # Both are drawn in landscape: rotation 90 or 270 depending on how the
    # module is mounted.
    'sh1107': BackendSpec('sh1107', 'mono1-vlsb', False, _sh1107, rotates=True,
                          layout='compact_128x64', allowed_rotations=(90, 270),
                          system_screens=False),
    'st7735s': BackendSpec('st7735s', 'rgb565', True, _st7735s, rotates=True,
                           layout='landscape_160x128', allowed_rotations=(90, 270),
                           needs_backlight_pin=True, system_screens=False),
}


def backend_for(controller):
    """Resolve a supported controller name, rejecting unregistered backends."""
    try:
        return BACKENDS[controller]
    except (KeyError, TypeError):
        raise ValueError('Unsupported display controller (supported: '
                         + ', '.join(BACKENDS) + ')') from None
