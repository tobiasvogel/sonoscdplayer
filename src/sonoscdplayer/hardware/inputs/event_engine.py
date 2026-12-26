"""Pure, hardware-independent GPIO event engine. No Sonos/device commands."""
from dataclasses import dataclass, field
import re
import tomllib

BUTTON_NAMES = ('power', 'connect', 'eject', 'previous', 'stop', 'playpause',
                'skip', 'volume_up', 'volume_dn', 'speaker_select')
# Buttons that may be left out (missing, -1 or ""): a speaker button is
# optional, and a player EJECT button is not needed when the drive's own
# eject button is within reach; its position can then be the speaker button.
OPTIONAL_BUTTONS = ('speaker_select', 'eject')

PULLS = {'off', 'up', 'down'}
LEVELS = {'high', 'low'}
TRANSITIONS = {
    (0, 1): 1, (1, 3): 1, (3, 2): 1, (2, 0): 1,
    (1, 0): -1, (3, 1): -1, (2, 3): -1, (0, 2): -1,
}

@dataclass(frozen=True)
class ButtonConfig:
    """Source, pull, active level and debounce time of one button."""
    pin: int | str
    pull: str
    active_level: str
    debounce_ms: int

@dataclass(frozen=True)
class EncoderConfig:
    """Pins, steps per detent and direction of the rotary encoder."""
    channel_a_pin: int
    channel_b_pin: int
    switch: ButtonConfig
    pull: str
    steps_per_detent: int
    invert_direction: bool

@dataclass(frozen=True)
class ShiftRegisterConfig:
    """Pins and chip count of the 74HC165 shift registers."""
    load_pin: int
    clock_pin: int
    data_pin: int
    chips: int


@dataclass(frozen=True)
class Config:
    """The complete input configuration (interface.toml)."""
    buttons: dict
    encoder: EncoderConfig
    poll_interval_ms: int
    power_hold_ms: int = 3000
    shift_registers: dict = field(default_factory=dict)
    # auto-repeat of held volume buttons.
    volume_repeat_delay_ms: int = 750
    volume_repeat_interval_ms: int = 250


def _active_level_setting(value):
    if value not in LEVELS:
        raise ValueError(f'Invalid active_level: {value!r}')
    return value


def _pull(value):
    if value not in PULLS:
        raise ValueError(f'Invalid pull: {value!r}')
    return value


def _milliseconds_setting(value, setting_name, max_value=250):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= max_value:
        raise ValueError(f'{setting_name} must be an integer between 0 and {max_value}')
    return value


def _pin(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 27:
        raise ValueError(f'Invalid BCM pin: {value!r}')
    return value


def _button_source(value, registers):
    if isinstance(value, str) and ':' in value:
        match = re.fullmatch(r'([A-Za-z][A-Za-z0-9_]*):([0-9]+)', value)
        if match is None:
            raise ValueError(f'Invalid shift register channel: {value!r}')
        name, index_text = match.groups()
        if name not in registers or int(index_text) >= registers[name].chips * 8:
            raise ValueError(f'Unknown or out-of-range shift register channel: {value!r}')
        if index_text != str(int(index_text)):
            raise ValueError(f'Noncanonical shift register channel: {value!r}')
        return value
    return _pin(value)


REGISTER_KEYS = {'type', 'load_pin', 'clock_pin', 'data_pin', 'chips'}


def _registers(shift_registers_table):
    if not isinstance(shift_registers_table, dict):
        raise ValueError('shift_registers must be a table')
    registers = {}
    for name, values in shift_registers_table.items():
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', name):
            raise ValueError(f'Invalid shift register identifier: {name!r}')
        if not isinstance(values, dict) or values.get('type') != '74hc165':
            raise ValueError(f'{name}: type must be 74hc165')
        unknown = set(values) - REGISTER_KEYS
        if unknown:
            raise ValueError(f'{name}: unknown setting(s): {sorted(unknown)}')
        for setting_name in ('load_pin', 'clock_pin', 'data_pin'):
            if setting_name not in values:
                raise ValueError(f'{name}: missing {setting_name}')
        chips = values.get('chips', 1)
        if type(chips) is not int or not 1 <= chips <= 8:
            raise ValueError(f'{name}: chips must be between 1 and 8')
        registers[name] = ShiftRegisterConfig(
            _pin(values['load_pin']), _pin(values['clock_pin']),
            _pin(values['data_pin']), chips)
    return registers


def load_config(path):
    """Read and validate interface.toml.

    Raises:
        ValueError: an invalid pin, channel, timing or combination.
    """
    with open(path, 'rb') as config_file:
        interface_toml = tomllib.load(config_file)
    gpio = interface_toml.get('gpio', {})
    if gpio.get('numbering', 'BCM') != 'BCM':
        raise ValueError('Only BCM numbering is supported')
    poll = _milliseconds_setting(gpio.get('poll_interval_ms', 2), 'poll_interval_ms', 1000)
    if poll == 0:
        raise ValueError('poll_interval_ms must be >=1')
    defaults = interface_toml.get('input_defaults', {})
    overrides = interface_toml.get('button_overrides', {})
    unknown = set(overrides) - set(BUTTON_NAMES)
    if unknown:
        raise ValueError(f'Unknown button override: {sorted(unknown)}')
    registers = _registers(interface_toml.get('shift_registers', {}))
    buttons_table = interface_toml['buttons']
    buttons = {}
    pins = []
    for name in BUTTON_NAMES:
        configured_pin = (buttons_table.get(name, -1) if name in OPTIONAL_BUTTONS
                          else buttons_table[name])
        if name in OPTIONAL_BUTTONS and configured_pin in (-1, '', 'null'):
            # TOML has no null literal. Missing, -1 and an empty quoted value
            # mean that this optional button is not installed.
            if name in overrides:
                raise ValueError(f'Cannot override an unassigned {name}')
            continue
        values = defaults | overrides.get(name, {})
        source = _button_source(configured_pin, registers)
        pull = _pull(values.get('pull', 'off'))
        if isinstance(source, str) and pull != 'off':
            raise ValueError(f'{name}: pull applies only to direct GPIO buttons')
        button = ButtonConfig(source, pull,
                              _active_level_setting(values.get('active_level', 'high')),
                              _milliseconds_setting(values.get('debounce_ms', 0), 'debounce_ms'))
        buttons[name] = button
        pins.append(source)
    encoder_table = interface_toml['encoder']
    encoder_input_table = interface_toml.get('encoder_input', {})
    switch_button = ButtonConfig(
        _pin(encoder_table['encoder_sw']), _pull(encoder_input_table.get('pull', 'off')),
        _active_level_setting(encoder_input_table.get('active_level', 'low')),
        _milliseconds_setting(encoder_input_table.get('button_debounce_ms', 0),
                              'button_debounce_ms'))
    steps = encoder_input_table.get('steps_per_detent', 4)
    if isinstance(steps, bool) or steps not in (1, 2, 4):
        raise ValueError('steps_per_detent must be 1, 2, or 4')
    invert = encoder_input_table.get('invert_direction', False)
    if not isinstance(invert, bool):
        raise ValueError('invert_direction must be bool')
    encoder = EncoderConfig(_pin(encoder_table['encoder_a']), _pin(encoder_table['encoder_b']),
                            switch_button, _pull(encoder_input_table.get('pull', 'off')),
                            steps, invert)
    pins += [encoder.channel_a_pin, encoder.channel_b_pin, encoder.switch.pin]
    for shift_register in registers.values():
        pins.extend((shift_register.load_pin, shift_register.clock_pin, shift_register.data_pin))
    if len(pins) != len(set(pins)):
        raise ValueError('Duplicate GPIO pin assignment')
    hold = interface_toml.get('power', {}).get('long_press_ms', 3000)
    if isinstance(hold, bool) or not isinstance(hold, int) or not 3000 <= hold <= 10000:
        raise ValueError('power.long_press_ms must be an integer between 3000 and 10000')
    volume = interface_toml.get('volume', {})
    if not isinstance(volume, dict):
        raise ValueError('[volume] must be a table')
    unknown = set(volume) - {'repeat_delay_ms', 'repeat_interval_ms'}
    if unknown:
        raise ValueError(f'volume: unknown setting(s): {sorted(unknown)}')
    delay = volume.get('repeat_delay_ms', 750)
    interval = volume.get('repeat_interval_ms', 250)
    for setting_name, value, low, high in (('repeat_delay_ms', delay, 100, 5000),
                                           ('repeat_interval_ms', interval, 50, 2000)):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f'volume.{setting_name} must be an integer between {low} and {high}')
    return Config(buttons, encoder, poll, hold, registers, delay, interval)


class Button:
    """Debounces one button."""
    def __init__(self, config, initial, now_ms):
        self.config = config
        self.stable = self._active(initial)
        self.candidate = self.stable
        self.changed_at = now_ms

    def _active(self, pin_level):
        return bool(pin_level) == (self.config.active_level == 'high')

    def update(self, pin_level, now_ms):
        """Feed a raw level; returns 'pressed' or 'released' on a stable change."""
        active = self._active(pin_level)
        if active != self.candidate:
            self.candidate = active
            self.changed_at = now_ms
        if active == self.stable or now_ms - self.changed_at < self.config.debounce_ms:
            return None
        self.stable = active
        return 'pressed' if active else 'released'


class InputEngine:
    """Call sample({bcm_pin: level}, monotonic_ms). Returns [(name, event), ...]."""
    def __init__(self, config, levels, now_ms=0):
        self.config = config
        self.buttons = {name: Button(button_config, levels[button_config.pin], now_ms)
                        for name, button_config in config.buttons.items()}
        self.buttons['encoder_sw'] = Button(config.encoder.switch,
                                            levels[config.encoder.switch.pin], now_ms)
        self.enc_last = (int(bool(levels[config.encoder.channel_a_pin])) << 1) | int(bool(levels[config.encoder.channel_b_pin]))
        self.enc_acc = 0

    def sample(self, levels, now_ms):
        """Feed all raw levels of one sampling round; returns the resulting events."""
        events = []
        for name, button in self.buttons.items():
            button_event = button.update(levels[button.config.pin], now_ms)
            if button_event:
                events.append((name, button_event))
        encoder_config = self.config.encoder
        new = ((int(bool(levels[encoder_config.channel_a_pin])) << 1)
               | int(bool(levels[encoder_config.channel_b_pin])))
        if new != self.enc_last:
            delta = TRANSITIONS.get((self.enc_last, new), 0)
            if not delta:
                self.enc_acc = 0 # illegal two-bit jump: ignore, resynchronize
            else:
                self.enc_acc += -delta if encoder_config.invert_direction else delta
                if abs(self.enc_acc) >= encoder_config.steps_per_detent:
                    events.append(('encoder', 'right' if self.enc_acc > 0 else 'left'))
                    self.enc_acc = 0
            self.enc_last = new
        return events
