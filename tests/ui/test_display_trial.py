"""Offline local trial tests: no hardware, RPC or system services."""
from dataclasses import replace
from random import Random

import pytest

from sonoscdplayer.hardware.displays.pins import DisplayPins
from sonoscdplayer.hardware.inputs.event_engine import ButtonConfig, EncoderConfig, Config
from sonoscdplayer.ui.display_trial import LocalEncoder, run_trial, TEST_CONTRAST
from sonoscdplayer.ui.display_confirmation import DisplayConfirmation


class GPIO:
    BCM, IN, PUD_OFF, PUD_UP, PUD_DOWN = range(5)

    def __init__(self):
        self.raw = {5: 0, 6: 0, 16: 1}
        self.setup_pins = []
        self.cleaned = []

    def setmode(self, mode):
        assert mode == self.BCM

    def setup(self, pin, mode, **kwargs):
        self.setup_pins.append(pin)

    def input(self, pin):
        return self.raw[pin]

    def cleanup(self, pins):
        self.cleaned.extend(pins)


class Driver:
    def __init__(self, config, fail=False):
        self.config = config
        self.fail = fail
        self.calls = []

    def open(self, *, adopt_existing):
        self.calls.append(('open', adopt_existing))

    def set_contrast(self, value):
        self.calls.append(('contrast', value))

    def show(self, frame):
        self.calls.append(('show', frame))
        if self.fail:
            raise OSError('SPI unavailable')

    def close(self, *, blank):
        self.calls.append(('close', blank))


def interface(debounce=0, invert=False):
    return Config({'playpause': ButtonConfig(17, 'off', 'high', 0)},
                  EncoderConfig(5, 6, ButtonConfig(16, 'up', 'low', debounce),
                                'up', 1, invert), 2)


class Clock:
    now = 0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += round(seconds * 1_000_000_000)


def presenter(session, *, color, language, show_image, clock_ns):
    assert show_image(session.view.revision) is True
    return session.presented(session.view.revision, now_ns=clock_ns())


@pytest.mark.parametrize('invert,expected', [(False, 1), (True, -1)])
def test_only_encoder_pins_and_existing_direction(invert, expected):
    gpio = GPIO()
    reader = LocalEncoder(interface(invert=invert), gpio)
    reader.open()
    reader.reset(0)
    gpio.raw[6] = 1
    assert reader.sample(2_000_000) == (False, expected)
    reader.close()
    assert gpio.setup_pins == gpio.cleaned == [5, 6, 16]


def test_held_switch_and_debounce():
    gpio = GPIO()
    gpio.raw[16] = 0
    reader = LocalEncoder(interface(debounce=10), gpio)
    reader.open()
    reader.reset(0)
    assert reader.sample(1_000_000) is None
    assert reader.sample(11_000_000) == (True, 0)
    gpio.raw[16] = 1
    assert reader.sample(12_000_000) == (True, 0)
    assert reader.sample(22_000_000) == (False, 0)
    gpio.raw[16] = 0
    assert reader.sample(23_000_000) is None
    reader.close()


@pytest.mark.parametrize('controller', ['ssd1327', 'ssd1351'])
def test_timeout_releases_hardware_without_extra_frame(controller):
    clock, gpio, drivers = Clock(), GPIO(), []
    def factory(config):
        drivers.append(Driver(config))
        return drivers[-1]
    result = run_trial(DisplayPins(controller=controller, ambient_auto=True,
                                   adopt_boot_splash=True, contrast=3),
                       interface(), deadline_ns=20_000_000, language='de',
                       clock=clock, sleep=clock.sleep, gpio=gpio, make_driver=factory,
                       pack=lambda image, **kw: image, present=presenter)
    assert result == 'timed_out'
    driver = drivers[0]
    assert not driver.config.ambient_auto and not driver.config.adopt_boot_splash
    assert driver.config.contrast == TEST_CONTRAST
    assert driver.calls == [('open', False), ('contrast', TEST_CONTRAST),
                            ('show', 0), ('close', False)]
    assert gpio.cleaned == [5, 6, 16]


def test_spi_failure_releases_encoder_and_propagates():
    clock, gpio = Clock(), GPIO()
    driver = Driver(DisplayPins(), fail=True)
    with pytest.raises(OSError):
        run_trial(DisplayPins(), interface(), deadline_ns=20_000_000, language='de',
                  clock=clock, sleep=clock.sleep, gpio=gpio, make_driver=lambda _: driver,
                  pack=lambda image, **kw: image, present=presenter)
    assert driver.calls[-1] == ('close', False)
    assert gpio.cleaned == [5, 6, 16]


def test_expired_deadline_never_opens_hardware():
    clock = Clock()
    clock.now = 100
    assert run_trial(DisplayPins(), interface(), deadline_ns=100, language='de',
                     clock=clock, make_driver=lambda _: pytest.fail('hardware opened')) == 'timed_out'


def test_conflicting_encoder_rejected_before_hardware():
    cfg = interface()
    cfg = replace(cfg, encoder=replace(cfg.encoder, a=25))
    with pytest.raises(ValueError, match='overlaps'):
        run_trial(DisplayPins(), cfg, deadline_ns=100, language='de', clock=Clock(),
                  make_driver=lambda _: pytest.fail('hardware opened'))


def test_invalidate_input_cannot_confirm_partial_press():
    session = DisplayConfirmation(color=True, now_ns=0, deadline_ns=1000, rng=Random(1))
    session.presented(0, now_ns=1)
    session.sample(pressed=False, now_ns=2)
    session.sample(pressed=False, turn=1, now_ns=3)
    session.presented(1, now_ns=4)
    session.sample(pressed=False, now_ns=5)
    session.sample(pressed=True, now_ns=6)
    session.invalidate_input()
    session.sample(pressed=False, now_ns=7)
    assert session.view.status == 'pending' and session.view.step == 1
