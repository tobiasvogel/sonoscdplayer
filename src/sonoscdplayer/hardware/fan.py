"""Case fan on a GPIO pin, switched by the Raspberry Pi kernel.

The ``gpio-fan`` device tree overlay turns the pin on above ``on_celsius``
and off again below ``off_celsius``, from boot to power-off and whether or
not the SonosCDPlayer services run. This module only reads ``[fan]`` from
player.toml and builds the config.txt line; tools/fan_config.py writes it.
"""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_ON = 55
DEFAULT_OFF = 45


def missing_temperature_values(section):
    """``{(fan, key): default}`` for the switching temperatures a [fan] section lacks.

    Turning the fan on writes them, so player.toml shows the values in use
    (configurations from before the fan existed have no such lines).
    """
    defaults = {'on_celsius': DEFAULT_ON, 'off_celsius': DEFAULT_OFF}
    return {('fan', setting_name): value for setting_name, value in defaults.items()
            if setting_name not in section}


@dataclass(frozen=True)
class FanConfig:
    """``[fan]`` in player.toml: GPIO pin and the temperatures that switch the fan."""
    enabled: bool = False
    pin: int | None = None
    on_celsius: int = DEFAULT_ON
    off_celsius: int = DEFAULT_OFF

    def overlay_line(self):
        """The config.txt line, e.g. ``dtoverlay=gpio-fan,gpiopin=16,temp=55000,hyst=10000``."""
        if not self.enabled:
            return None
        return (f'dtoverlay=gpio-fan,gpiopin={self.pin},temp={self.on_celsius * 1000},'
                f'hyst={(self.on_celsius - self.off_celsius) * 1000}')


def fan_config(player):
    """``FanConfig`` from a parsed player.toml; no ``[fan]`` means no fan.

    Raises:
        ValueError: invalid settings (message names the setting).
    """
    section = player.get('fan', {}) if isinstance(player, dict) else None
    if not isinstance(section, dict):
        raise ValueError('[fan] must be a table')
    unknown = set(section) - {'enabled', 'pin', 'on_celsius', 'off_celsius'}
    if unknown:
        raise ValueError('[fan] has unknown settings: ' + ', '.join(sorted(unknown)))
    enabled = section.get('enabled', False)
    if type(enabled) is not bool:
        raise ValueError('fan.enabled must be true or false')
    on_celsius = section.get('on_celsius', DEFAULT_ON)
    off_celsius = section.get('off_celsius', DEFAULT_OFF)
    for name, value in (('on_celsius', on_celsius), ('off_celsius', off_celsius)):
        if type(value) is not int or not 30 <= value <= 80:
            raise ValueError(f'fan.{name} must be a whole number from 30 to 80')
    if off_celsius >= on_celsius:
        raise ValueError('fan.off_celsius must be lower than fan.on_celsius')
    pin = section.get('pin')
    if enabled and (type(pin) is not int or not 0 <= pin <= 27):
        raise ValueError('fan.pin must be a BCM pin from 0 to 27 when the fan is enabled')
    return FanConfig(enabled, pin if enabled else None, on_celsius, off_celsius)
