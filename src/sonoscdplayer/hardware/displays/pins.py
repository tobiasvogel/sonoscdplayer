"""Display configuration shared by runtime, boot and shutdown tools."""
from dataclasses import dataclass
from pathlib import Path
import tomllib
from sonoscdplayer.hardware.displays.runtime import backend_for


@dataclass(frozen=True)
class DisplayPins:
    """Controller, bus, DC and RESET pins of the display (``[display]`` in player.toml)."""
    controller: str = 'ssd1327'
    # spi or i2c; empty = how the controller is connected (see runtime.BACKENDS).
    interface: str = ''
    spi_bus: int = 0
    spi_device: int = 0
    dc_pin: int = 25
    rst_pin: int = 24
    rotation: int = 0
    color_order: str = 'rgb'
    # Panel light on its own GPIO pin (ST7735S); -1 = none. BCM9 (SPI MISO)
    # is possible with the spi0-1cs,no_miso overlay, which setup writes.
    backlight_pin: int = -1
    # How the backlight is driven: auto | switch | software_pwm | hardware_pwm
    # (see hardware/displays/backlight.py); auto picks hardware PWM where the
    # pin can do it, otherwise software PWM.
    backlight_control: str = 'auto'
    spi_hz: int = 2_000_000
    contrast: int = 128
    ambient_auto: bool = False
    adopt_boot_splash: bool = False
    preserve_on_exit: bool = False
    recover_on_error: bool = False
    # Character LCDs (hd44780_*): I2C bus and address of the PCF8574 backpack.
    # Usually 0x27 (PCF8574) or 0x3F (PCF8574A); `i2cdetect -y 1` shows it.
    i2c_bus: int = 1
    i2c_address: int = 0x27

    def __post_init__(self):
        backend = backend_for(self.controller)
        if self.interface == '':
            object.__setattr__(self, 'interface', backend.interface)
        if type(self.interface) is not str or self.interface != backend.interface:
            raise ValueError(f'Unsupported display interface for {self.controller} '
                             f'(it needs interface = "{backend.interface}")')
        if type(self.i2c_bus) is not int or not 0 <= self.i2c_bus <= 9:
            raise ValueError('Display i2c_bus must be 0..9')
        if type(self.i2c_address) is not int or not 0x03 <= self.i2c_address <= 0x77:
            raise ValueError('Display i2c_address must be 0x03..0x77 (usually 0x27 or 0x3F)')
        if type(self.spi_bus) is not int or self.spi_bus != 0:
            raise ValueError('Only SPI0 is supported')
        if type(self.spi_device) is not int or self.spi_device != 0:
            raise ValueError('Only SPI0/CE0 is supported')
        if (type(self.dc_pin) is not int or type(self.rst_pin) is not int or
                not 0 <= self.dc_pin <= 27 or not 0 <= self.rst_pin <= 27):
            raise ValueError('Display pins must be BCM integers 0..27')
        if self.dc_pin == self.rst_pin:
            raise ValueError('Display DC and RESET pins must differ')
        if {self.dc_pin, self.rst_pin} & {7, 8, 9, 10, 11}:
            raise ValueError('Display DC/RESET must not overlap SPI0 pins')
        if type(self.rotation) is not int or self.rotation not in (0, 90, 180, 270):
            raise ValueError('Display rotation must be 0, 90, 180 or 270')
        if self.color_order not in ('rgb', 'bgr'):
            raise ValueError('Display color_order must be rgb or bgr')
        if self.rotation not in backend.allowed_rotations:
            raise ValueError(f'Display rotation for {self.controller} must be '
                             + ' or '.join(map(str, backend.allowed_rotations)))
        if type(self.backlight_pin) is not int or not -1 <= self.backlight_pin <= 27:
            raise ValueError('Display backlight_pin must be -1 or a BCM integer 0..27')
        if backend.needs_backlight_pin and self.backlight_pin == -1:
            raise ValueError(f'{self.controller} needs backlight_pin (the BL wire; '
                             'usually 9 with the no_miso overlay)')
        if not backend.needs_backlight_pin and self.backlight_pin != -1:
            raise ValueError(f'{self.controller} has no separate backlight; set backlight_pin = -1')
        if self.backlight_pin in (7, 8, 10, 11, self.dc_pin, self.rst_pin):
            raise ValueError('Display backlight_pin must not be an SPI0, DC or RESET pin')
        from sonoscdplayer.hardware.displays.backlight import (BACKLIGHT_CONTROLS,
                                                               resolve_backlight_control)
        if self.backlight_control not in BACKLIGHT_CONTROLS:
            raise ValueError('Display backlight_control must be one of '
                             + ', '.join(BACKLIGHT_CONTROLS))
        if self.backlight_pin != -1:
            resolve_backlight_control(self.backlight_control, self.backlight_pin)
        if not backend.color and self.color_order != 'rgb':
            raise ValueError('Configured grayscale backend does not support BGR')
        if type(self.spi_hz) is not int or not 100_000 <= self.spi_hz <= 8_000_000:
            raise ValueError('Display spi_hz must be 100000..8000000')
        if type(self.contrast) is not int or not 0 <= self.contrast <= 255:
            raise ValueError('Display contrast must be 0..255')
        for setting_name in ('ambient_auto', 'adopt_boot_splash', 'preserve_on_exit',
                             'recover_on_error'):
            if type(getattr(self, setting_name)) is not bool:
                raise ValueError('Display ' + setting_name + ' must be boolean')


def load_display_pins(path):
    """Read only [display] from TOML. Never modify the configuration."""
    with open(Path(path), 'rb') as stream:
        document = tomllib.load(stream)
    values = document.get('display', {})
    if not isinstance(values, dict):
        raise ValueError('[display] must be a table')
    allowed = set(DisplayPins.__dataclass_fields__)
    unknown = set(values) - allowed
    if unknown:
        raise ValueError('Unknown display setting: ' + ', '.join(sorted(unknown)))
    return DisplayPins(**values)
