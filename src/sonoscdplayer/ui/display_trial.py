"""Exclusive local visual trial worker; never starts services or commits state.

Run in a separately supervised process. The coordinator must gate every other
GPIO/display consumer first and terminate/reap this worker before recovery.
No network, player commands, automatic brightness or native shutdown calls.
"""
from dataclasses import replace
import time

from sonoscdplayer.hardware.displays.runtime import backend_for
from sonoscdplayer.hardware.inputs.event_engine import InputEngine
from sonoscdplayer.ui.display_confirmation import DisplayConfirmation
from sonoscdplayer.ui.renderers.oled_128_confirmation import (
    present_confirmation, remaining_seconds,
)

TEST_CONTRAST = 128
MAX_SAMPLE_GAP_NS = 100_000_000


def boottime_ns():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


class LocalEncoder:
    """Read only the three direct encoder pins using the existing decoder."""

    def __init__(self, config, gpio):
        self.config = replace(config, buttons={}, shift_registers={})
        self.gpio = gpio
        e = config.encoder
        self.pins = {e.a: e.pull, e.b: e.pull, e.switch.pin: e.switch.pull}
        self.owned = []
        self.engine = None
        self.ready_at = 0

    def open(self):
        gpio = self.gpio
        pulls = {'off': gpio.PUD_OFF, 'up': gpio.PUD_UP, 'down': gpio.PUD_DOWN}
        gpio.setmode(gpio.BCM)
        for pin, pull in self.pins.items():
            gpio.setup(pin, gpio.IN, pull_up_down=pulls[pull])
            self.owned.append(pin)

    def levels(self):
        return {pin: self.gpio.input(pin) for pin in self.pins}

    def reset(self, now):
        self.engine = InputEngine(self.config, self.levels(), now // 1_000_000)
        self.ready_at = now + self.config.encoder.switch.debounce_ms * 1_000_000

    def sample(self, now):
        levels = self.levels()
        events = self.engine.sample(levels, now // 1_000_000)
        switch = self.engine.buttons['encoder_sw']
        turn = next((1 if event == 'right' else -1 for name, event in events
                     if name == 'encoder'), 0)
        if now < self.ready_at:
            return None
        # Never arm from an apparent release while a raw press is debouncing.
        if not switch.stable and switch.candidate:
            return None
        return switch.stable, turn

    def close(self):
        if self.owned:
            self.gpio.cleanup(tuple(self.owned))
            self.owned.clear()


def run_trial(display, interface, *, deadline_ns, language, clock=boottime_ns,
              sleep=time.sleep, gpio=None, rng=None, make_driver=None,
              pack=None, present=present_confirmation):
    """Return pending trial's terminal status only after releasing hardware.

    The absolute deadline is supplied by the trusted parent, never recreated.
    Exceptions propagate as worker failure. The parent must independently
    enforce the deadline even if a hardware call blocks. A successful SPI
    write is not proof of visibility; only both local answers count.
    """
    spec = backend_for(display.controller)
    session = DisplayConfirmation(color=spec.color, now_ns=clock(),
                                  deadline_ns=deadline_ns, rng=rng)
    if session.view.status != 'pending':
        return session.view.status
    e = interface.encoder
    pins = (e.a, e.b, e.switch.pin)
    if len(set(pins)) != 3 or set(pins) & {display.dc_pin, display.rst_pin, 7, 8, 9, 10, 11}:
        raise ValueError('encoder overlaps display or SPI pins')
    if gpio is None:
        import RPi.GPIO as gpio
    if pack is None:
        from sonoscdplayer.hardware.displays.frames import image_to_frame
        pack = image_to_frame
    encoder = LocalEncoder(interface, gpio)
    fixed = replace(display, contrast=TEST_CONTRAST, ambient_auto=False,
                    adopt_boot_splash=False, recover_on_error=False)
    driver = (make_driver or spec.create)(fixed)
    try:
        encoder.open()
        driver.open(adopt_existing=False)
        driver.set_contrast(TEST_CONTRAST)

        def show(image):
            driver.show(pack(image, color=spec.color))
            return True

        last = clock()
        revision = seconds = None
        while session.view.status == 'pending':
            now = clock()
            view = session.view
            if now >= deadline_ns:
                session.tick(now)
                break
            remaining = remaining_seconds(deadline_ns, now)
            if view.revision != revision or remaining != seconds:
                # No partially observed press/detent may cross a blocking draw.
                session.invalidate_input()
                present(session, color=spec.color, language=language,
                        show_image=show, clock_ns=clock)
                revision, seconds = view.revision, remaining
                last = clock()
                encoder.reset(last)
            elif now - last > MAX_SAMPLE_GAP_NS:
                session.invalidate_input()
                encoder.reset(now)
                last = now
            else:
                # sample() requires strictly newer time than the last tick.
                sample = encoder.sample(now)
                if sample is not None:
                    pressed, turn = sample
                    session.sample(pressed=pressed, turn=turn, now_ns=clock())
                last = now
            if session.view.status == 'pending':
                sleep(min(interface.poll_interval_ms, 10) / 1000)
        return session.view.status
    finally:
        try:
            # Do not issue any further frame or display-off command on failure.
            driver.close(blank=False)
        finally:
            encoder.close()
