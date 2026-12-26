"""Backlight of LCD panels (ST7735S and later ones) on a GPIO pin.

Three ways to drive the backlight pin ("backlight_control" in [display]):

  switch        on or off only (GPIOBacklight)
  software_pwm  dimmed by RPi.GPIO's software-timed PWM: any free pin, but
                the timing depends on system load, so at low brightness the
                light may flicker slightly (SoftwarePWMBacklight)
  hardware_pwm  dimmed by the Raspberry Pi's PWM hardware through the
                kernel's sysfs interface: flicker-free, but only on BCM12,
                13, 18 or 19 and with a pwm overlay in config.txt
                (HardwarePWMBacklight)

All of them take a brightness 0..255 like the OLED contrast; 0 is the
dimmest visible level, not off. Switching off is a separate call (standby).
"""
from dataclasses import dataclass
import os
from pathlib import Path
import time
from typing import Protocol

BACKLIGHT_CONTROLS = ('auto', 'switch', 'software_pwm', 'hardware_pwm')
# Raspberry Pi 4 (BCM2711): PWM channel and pin function of each capable pin.
HARDWARE_PWM_PINS = {12: (0, 4), 13: (1, 4), 18: (0, 2), 19: (1, 2)}
SOFTWARE_PWM_HZ = 500
HARDWARE_PWM_HZ = 20000
# Duty cycle at brightness 0: dim but still readable.
MINIMUM_DUTY = 0.03


def duty_for_brightness(brightness):
    """Duty cycle 0..1 for brightness 0..255, roughly even steps to the eye."""
    if type(brightness) is not int or not 0 <= brightness <= 255:
        raise ValueError('brightness must be an integer 0..255')
    return MINIMUM_DUTY + (1 - MINIMUM_DUTY) * (brightness / 255) ** 2


def resolve_backlight_control(control, pin):
    """``auto``: hardware PWM where the pin can do it, otherwise software PWM."""
    if control not in BACKLIGHT_CONTROLS:
        raise ValueError('backlight_control must be one of ' + ', '.join(BACKLIGHT_CONTROLS))
    if control == 'auto':
        return 'hardware_pwm' if pin in HARDWARE_PWM_PINS else 'software_pwm'
    if control == 'hardware_pwm' and pin not in HARDWARE_PWM_PINS:
        raise ValueError('hardware_pwm needs backlight_pin 12, 13, 18 or 19')
    return control


def hardware_pwm_overlay(pin):
    """The config.txt line that gives ``pin`` to the PWM hardware."""
    _, function = HARDWARE_PWM_PINS[pin]
    return f'dtoverlay=pwm,pin={pin},func={function}'


class Backlight(Protocol):
    """What a display driver needs from a backlight."""

    def open(self) -> None:
        """Take the pin."""
        ...

    def set(self, enabled: bool) -> None:
        """Switch the backlight on or off."""
        ...

    def set_brightness(self, brightness: int) -> None:
        """Brightness 0..255 while on; ignored where the light cannot be dimmed."""
        ...

    def release_lit(self) -> None:
        """Release the pin but leave the light on (picture kept after exit)."""
        ...

    def close(self) -> None:
        """Switch off and release the pin."""
        ...


@dataclass(frozen=True)
class BacklightConfig:
    """GPIO pin of the backlight and whether SPI MISO was released for it."""
    pin: int
    spi_miso_released: bool = False

    def __post_init__(self):
        if type(self.pin) is not int or not 0 <= self.pin <= 27:
            raise ValueError('backlight pin must be a BCM integer 0..27')
        if type(self.spi_miso_released) is not bool:
            raise ValueError('spi_miso_released must be boolean')
        if self.pin in (7, 8, 10, 11):
            raise ValueError('backlight must not overlap SPI0 pins')
        if self.pin == 9 and not self.spi_miso_released:
            raise ValueError('GPIO9 requires --spi-miso-released and a no_miso boot overlay')

    def validate_control_pins(self, spi_config):
        """Reject a backlight pin that is also used by the SPI bus or DC/RESET."""
        if self.pin in (spi_config.dc_pin, spi_config.rst_pin):
            raise ValueError('backlight must differ from DC and RESET')


class GPIOBacklight:
    """Waveshare BL input: active high; switched on or off only."""
    def __init__(self, config: BacklightConfig, *, gpio=None, gpio_warnings=False):
        self.config = config
        self.gpio = gpio
        self.gpio_warnings = gpio_warnings
        self.opened = False
        self._owned = False

    def open(self):
        """Take the pin as output, backlight off."""
        if self.opened:
            return
        try:
            if self.gpio is None:
                import RPi.GPIO as GPIO
                self.gpio = GPIO
            self.gpio.setwarnings(bool(self.gpio_warnings))
            self.gpio.setmode(self.gpio.BCM)
            if self.config.pin == 9 and self.gpio.gpio_function(9) != self.gpio.IN:
                raise ValueError('GPIO9 is not a free input; configure no_miso and reboot first')
            self._owned = True
            self.gpio.setup(self.config.pin, self.gpio.OUT, initial=self.gpio.LOW)
            self.opened = True
        except BaseException:
            try:
                self.close()
            except Exception:
                pass
            raise

    def set(self, enabled):
        """Switch the backlight on or off."""
        if type(enabled) is not bool:
            raise ValueError('backlight state must be boolean')
        if not self.opened:
            raise RuntimeError('backlight not opened')
        self.gpio.output(self.config.pin, self.gpio.HIGH if enabled else self.gpio.LOW)

    def set_brightness(self, brightness):
        """Cannot dim: the value is only checked."""
        duty_for_brightness(brightness)

    def release_lit(self):
        """Leave the pin high after the process ends (no GPIO cleanup)."""
        if self.opened:
            self.gpio.output(self.config.pin, self.gpio.HIGH)
        self.opened = False
        self._owned = False

    def close(self):
        """Switch off and release the pin."""
        self.opened = False
        if self._owned:
            self._owned = False
            try:
                self.gpio.output(self.config.pin, self.gpio.LOW)
            finally:
                self.gpio.cleanup([self.config.pin])


class SoftwarePWMBacklight(GPIOBacklight):
    """Dimmed by RPi.GPIO software PWM on any free pin."""

    def __init__(self, config, *, pwm_frequency_hz=SOFTWARE_PWM_HZ, gpio=None, gpio_warnings=False):
        super().__init__(config, gpio=gpio, gpio_warnings=gpio_warnings)
        if type(pwm_frequency_hz) is not int or not 50 <= pwm_frequency_hz <= 10000:
            raise ValueError('software PWM frequency must be 50..10000 Hz')
        self.pwm_frequency_hz = pwm_frequency_hz
        self._pwm = None
        self._lit = False
        self._duty = duty_for_brightness(255)

    def open(self):
        """Claim the pin and start PWM with the backlight off."""
        super().open()
        if self._pwm is None:
            self._pwm = self.gpio.PWM(self.config.pin, self.pwm_frequency_hz)
            self._pwm.start(0)

    def _apply(self):
        self._pwm.ChangeDutyCycle(round(self._duty * 100, 2) if self._lit else 0)

    def set(self, enabled):
        """Switch the backlight on (at the current brightness) or off.

        Raises:
            ValueError: ``enabled`` is not a bool.
            RuntimeError: the backlight is not opened.
        """
        if type(enabled) is not bool:
            raise ValueError('backlight state must be boolean')
        if not self.opened:
            raise RuntimeError('backlight not opened')
        self._lit = enabled
        self._apply()

    def set_brightness(self, brightness):
        """Brightness 0..255 for the lit backlight; applied at once when opened."""
        self._duty = duty_for_brightness(brightness)
        if self.opened:
            self._apply()

    def release_lit(self):
        """Software PWM ends with the process: leave the pin fully on instead."""
        if self._pwm is not None:
            self._pwm.stop()
            self._pwm = None
        super().release_lit()

    def close(self):
        """Stop PWM and release the pin."""
        if self._pwm is not None:
            try:
                self._pwm.stop()
            finally:
                self._pwm = None
        super().close()


class HardwarePWMBacklight:
    """Dimmed by the PWM hardware through /sys/class/pwm (flicker-free).

    Needs ``dtoverlay=pwm,pin=<pin>,func=<function>`` in config.txt (setup and
    update.sh write it) and the PWM channel of that pin on ``chip``. The
    channel numbers are those of the Raspberry Pi 4; other models may differ.
    """

    def __init__(self, config, *, chip=0, pwm_frequency_hz=HARDWARE_PWM_HZ,
                 sysfs=Path('/sys/class/pwm'), sleep=time.sleep):
        if config.pin not in HARDWARE_PWM_PINS:
            raise ValueError('hardware PWM needs backlight pin 12, 13, 18 or 19')
        if type(pwm_frequency_hz) is not int or not 100 <= pwm_frequency_hz <= 100000:
            raise ValueError('hardware PWM frequency must be 100..100000 Hz')
        self.config = config
        self.channel = HARDWARE_PWM_PINS[config.pin][0]
        self.chip_path = Path(sysfs) / f'pwmchip{chip}'
        self.period_ns = round(1e9 / pwm_frequency_hz)
        self.sleep = sleep
        self.opened = False
        self._lit = False
        self._duty = duty_for_brightness(255)

    @property
    def channel_path(self):
        """The sysfs directory of this PWM channel, e.g. ``/sys/class/pwm/pwmchip0/pwm2``."""
        return self.chip_path / f'pwm{self.channel}'

    def _write(self, name, value):
        with open(self.channel_path / name, 'w', encoding='ascii') as stream:
            stream.write(str(value))

    def open(self):
        """Export the channel, set the period, light off but enabled."""
        if self.opened:
            return
        if not self.chip_path.is_dir():
            raise RuntimeError(f'{self.chip_path} missing: add the pwm overlay to config.txt '
                               'and restart (setup and update.sh do this)')
        if not self.channel_path.is_dir():
            with open(self.chip_path / 'export', 'w', encoding='ascii') as stream:
                stream.write(str(self.channel))
        # udev gives the new files to the gpio group a moment after the export.
        for _ in range(50):
            if os.access(self.channel_path / 'period', os.W_OK):
                break
            self.sleep(0.02)
        self._write('duty_cycle', 0)
        self._write('period', self.period_ns)
        self._write('enable', 1)
        self.opened = True

    def _apply(self):
        self._write('duty_cycle', round(self.period_ns * self._duty) if self._lit else 0)

    def set(self, enabled):
        """Switch the backlight on (at the current brightness) or off.

        Raises:
            ValueError: ``enabled`` is not a bool.
            RuntimeError: the backlight is not opened.
        """
        if type(enabled) is not bool:
            raise ValueError('backlight state must be boolean')
        if not self.opened:
            raise RuntimeError('backlight not opened')
        self._lit = enabled
        self._apply()

    def set_brightness(self, brightness):
        """Brightness 0..255 for the lit backlight; applied at once when opened."""
        self._duty = duty_for_brightness(brightness)
        if self.opened:
            self._apply()

    def release_lit(self):
        """The PWM hardware keeps running after the process ends."""
        self.opened = False

    def close(self):
        """Light off; the channel stays exported for the next start."""
        if self.opened:
            self.opened = False
            self._write('duty_cycle', 0)


def backlight_for(pin, control, *, gpio_warnings=False):
    """The backlight object for ``[display] backlight_pin`` and ``backlight_control``."""
    config = BacklightConfig(pin, spi_miso_released=pin == 9)
    method = resolve_backlight_control(control, pin)
    if method == 'hardware_pwm':
        return HardwarePWMBacklight(config)
    if method == 'software_pwm':
        return SoftwarePWMBacklight(config, gpio_warnings=gpio_warnings)
    return GPIOBacklight(config, gpio_warnings=gpio_warnings)
