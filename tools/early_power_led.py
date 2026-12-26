#!/usr/bin/env python3
"""Early boot power LED breathe; independent of player, network and sensors."""
import argparse
import math
import os
import signal
import time
import tomllib

PIN=12
# Keep in sync with src/sonoscdplayer/system/config_paths.py; this script runs standalone at early boot.
DEFAULT_CONFIG_DIR='/etc/sonoscdplayer'


def default_config_path():
    return os.path.join(os.environ.get('SONOSCDPLAYER_CONFIG_DIR') or DEFAULT_CONFIG_DIR,
                        'player.toml')

PERIOD=2.0

def duty_at(seconds):
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError('elapsed seconds must be finite and nonnegative')
    phase=(seconds%PERIOD)/PERIOD
    return 70.0*(0.1+0.9*(1-math.cos(2*math.pi*phase))/2)

def configured_power_pin(path):
    """Read only the LED power pin from a local TOML configuration."""
    return configured_settings(path)[0]


def configured_settings(path):
    """Return (power pin, GPIO warnings) from a local TOML configuration.

    [gpio].warnings mirrors src/sonoscdplayer/system/gpio_settings.py (standalone at early boot).
    """
    with open(path, 'rb') as stream:
        document = tomllib.load(stream)
    gpio_section = document.get('gpio', {})
    if not isinstance(gpio_section, dict):
        raise ValueError('[gpio] must be a TOML table')
    warnings = gpio_section.get('warnings', False)
    if type(warnings) is not bool:
        raise ValueError('[gpio].warnings must be true or false')
    led = document.get('led_outputs', {})
    if not isinstance(led, dict):
        raise ValueError('led_outputs must be a TOML table')
    power = led.get('power_pin', PIN)
    connection = led.get('connection_pin', 13)
    if type(power) is not int or type(connection) is not int or {power, connection} != {12, 13}:
        raise ValueError('LED outputs must use BCM12 and BCM13 exactly once')
    return power, warnings


def run(gpio=None, *, pin=PIN, warnings=False):
    if type(pin) is not int or pin not in (12, 13):
        raise ValueError('early power LED pin must be BCM12 or BCM13')
    if gpio is None:
        import RPi.GPIO as gpio
    should_stop=False
    def on_signal(*_):
        nonlocal should_stop
        should_stop=True
    previous_handlers={signal_number:signal.getsignal(signal_number)
                       for signal_number in (signal.SIGINT,signal.SIGTERM)}
    pwm=None
    is_pin_claimed=False
    try:
        for signal_number in previous_handlers: signal.signal(signal_number,on_signal)
        if hasattr(gpio,'setwarnings'): gpio.setwarnings(bool(warnings))
        gpio.setmode(gpio.BCM)
        gpio.setup(pin,gpio.OUT,initial=gpio.HIGH)
        is_pin_claimed=True
        pwm=gpio.PWM(pin,200)
        pwm.start(duty_at(0))
        start=time.monotonic()
        while not should_stop:
            pwm.ChangeDutyCycle(duty_at(time.monotonic()-start))
            time.sleep(.025)
    finally:
        if pwm is not None: pwm.stop()
        if is_pin_claimed:
            gpio.output(pin,gpio.LOW)
            gpio.cleanup(pin)
        for signal_number,handler in previous_handlers.items(): signal.signal(signal_number,handler)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--config', help='TOML containing [led_outputs] pins '
                        '(default: player.toml in the standard config directory, if present)')
    args=parser.parse_args()
    if not args.execute: parser.error('GPIO access requires --execute')
    if args.config:
        pin,warnings=configured_settings(args.config)
    else:
        # Early boot must never fail on a missing file: fall back to BCM12.
        path=default_config_path()
        pin,warnings=configured_settings(path) if os.path.isfile(path) else (PIN,False)
    run(pin=pin,warnings=warnings)

if __name__=='__main__': main()
