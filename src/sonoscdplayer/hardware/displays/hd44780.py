"""Character LCD (HD44780, 16x2 or 20x4) on a PCF8574 I2C backpack.

The common backpacks wire the PCF8574 like this:

    P0 = RS   P1 = RW   P2 = E   P3 = backlight   P4..P7 = D4..D7

The LCD runs in 4-bit mode; RW stays low (write only). The I2C bus is used
through /dev/i2c-N with plain writes, so no extra Python package is needed.

Text comes as CharacterFrame rows. Umlauts and the play and pause symbols
are put into the LCD's own character memory (CGRAM), so they look the same
whichever character ROM (A00 or A02) the module has; the stop symbol is the
full block (0xFF), which both ROMs have. Everything else is plain ASCII.
The display service hands over rows that use only these characters
(ui/renderers/character_layout.py, ``glyphs=DISPLAY_GLYPHS``).

The class has the interface of the display service: open, show,
set_contrast (backlight on/off; the contrast itself is the backpack's
potentiometer), set_display (standby), close(blank) and recover_once.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import time

from sonoscdplayer.ui.displays.backend import CharacterFrame, validate_frame
from sonoscdplayer.ui.displays.capabilities import DisplayCapabilities

REGISTER_SELECT = 0x01
ENABLE = 0x04
BACKLIGHT = 0x08

CLEAR_DISPLAY = 0x01
ENTRY_MODE_LEFT_TO_RIGHT = 0x06
DISPLAY_ON_NO_CURSOR = 0x0C
DISPLAY_OFF = 0x08
FUNCTION_4BIT_TWO_LINES = 0x28
SET_CGRAM_ADDRESS = 0x40
SET_DDRAM_ADDRESS = 0x80

# DDRAM start address of each row (20x4: rows 3 and 4 continue rows 1 and 2).
ROW_ADDRESSES = (0x00, 0x40, 0x14, 0x54)

# Own characters, 5x8 dots, one byte per dot row (top first). Slot = code.
CUSTOM_CHARACTERS = (
    ('▶', (0x10, 0x18, 0x1C, 0x1E, 0x1C, 0x18, 0x10, 0x00)),
    ('⏸', (0x00, 0x1B, 0x1B, 0x1B, 0x1B, 0x1B, 0x1B, 0x00)),
    ('ä', (0x0A, 0x00, 0x0E, 0x01, 0x0F, 0x11, 0x0F, 0x00)),
    ('ö', (0x0A, 0x00, 0x0E, 0x11, 0x11, 0x11, 0x0E, 0x00)),
    ('ü', (0x0A, 0x00, 0x11, 0x11, 0x11, 0x13, 0x0D, 0x00)),
    ('Ä', (0x0A, 0x00, 0x0E, 0x11, 0x1F, 0x11, 0x11, 0x00)),
    ('Ö', (0x0A, 0x00, 0x0E, 0x11, 0x11, 0x11, 0x0E, 0x00)),
    ('Ü', (0x0A, 0x00, 0x11, 0x11, 0x11, 0x11, 0x0E, 0x00)),
)
FULL_BLOCK = 0xFF
CHARACTER_CODES = {character: slot for slot, (character, _) in enumerate(CUSTOM_CHARACTERS)}
CHARACTER_CODES.update({'■': FULL_BLOCK, '█': FULL_BLOCK})
# Characters the layout may keep instead of replacing them with ASCII.
DISPLAY_GLYPHS = frozenset(CHARACTER_CODES)
# Both ROMs differ from ASCII here (A00: yen sign and arrows).
ASCII_DIFFERENCES = {'\\': ord('/'), '~': ord('-')}

SIZES = {'16x2': (16, 2), '20x4': (20, 4)}


def custom_character_bytes():
    """The 64 bytes for CGRAM (eight characters of eight dot rows)."""
    return bytes(row for _, rows in CUSTOM_CHARACTERS for row in rows)


def encode_row(text):
    """One row of text as LCD character codes; unknown characters become '?'."""
    codes = bytearray()
    for character in text:
        if character in CHARACTER_CODES:
            codes.append(CHARACTER_CODES[character])
        elif character in ASCII_DIFFERENCES:
            codes.append(ASCII_DIFFERENCES[character])
        elif 32 <= ord(character) <= 126:
            codes.append(ord(character))
        else:
            codes.append(ord('?'))
    return bytes(codes)


@dataclass(frozen=True)
class DisplayConfig:
    """Size and I2C address of the character LCD."""
    columns: int = 16
    rows: int = 2
    bus: int = 1
    address: int = 0x27

    def __post_init__(self):
        if (self.columns, self.rows) not in SIZES.values():
            raise ValueError('character display must be 16x2 or 20x4')
        if type(self.bus) is not int or not 0 <= self.bus <= 9:
            raise ValueError('I2C bus must be 0..9')
        if type(self.address) is not int or not 0x03 <= self.address <= 0x77:
            raise ValueError('I2C address must be 0x03..0x77')

    @property
    def capabilities(self):
        """What the renderers may draw on this display (character grid, CGRAM symbols)."""
        return DisplayCapabilities(kind='character', columns=self.columns, rows=self.rows,
                                   charset='hd44780-cgram')


def hd44780_config(display_pins, size):
    """Driver settings from ``[display]`` for a 16x2 or 20x4 module."""
    columns, rows = SIZES[size]
    return DisplayConfig(columns=columns, rows=rows, bus=display_pins.i2c_bus,
                         address=display_pins.i2c_address)


class I2CDevice:
    """Plain byte writes to one I2C address through /dev/i2c-N."""
    I2C_SLAVE = 0x0703

    def __init__(self, bus, address):
        self.path = f'/dev/i2c-{bus}'
        self.address = address
        self.descriptor = None

    def open(self):
        """Open the bus and select the module's address.

        Raises:
            OSError: the bus or the address cannot be used.
        """
        import fcntl
        self.descriptor = os.open(self.path, os.O_RDWR)
        try:
            fcntl.ioctl(self.descriptor, self.I2C_SLAVE, self.address)
        except BaseException:
            self.close()
            raise

    def write(self, i2c_bytes):
        """Send bytes to the module.

        Raises:
            RuntimeError: the device is not opened.
            OSError: the write failed or was short.
        """
        if self.descriptor is None:
            raise RuntimeError('I2C device not opened')
        if os.write(self.descriptor, i2c_bytes) != len(i2c_bytes):
            raise OSError('short I2C write')

    def close(self):
        """Close the bus; safe to call more than once."""
        if self.descriptor is not None:
            descriptor, self.descriptor = self.descriptor, None
            os.close(descriptor)


class HD44780:
    """HD44780 character LCD behind a PCF8574 backpack."""

    def __init__(self, device, config=DisplayConfig(), *, backlight_on=True,
                 sleep=time.sleep):
        self.device = device
        self.config = config
        self.capabilities = config.capabilities
        self.backlight_on = backlight_on
        self.sleep = sleep
        self.opened = False
        # What each row shows now; only changed rows are written again.
        self.shown_rows = [None] * config.rows

    # -- bus ---------------------------------------------------------------
    def _light_bit(self):
        return BACKLIGHT if self.backlight_on else 0

    def _nibble_bytes(self, nibble, register_select):
        """The three expander states that clock one 4-bit nibble into the LCD."""
        value = ((nibble & 0x0F) << 4) | register_select | self._light_bit()
        return bytes((value | ENABLE, value, value))

    def _byte_bytes(self, value, register_select):
        return (self._nibble_bytes(value >> 4, register_select)
                + self._nibble_bytes(value, register_select))

    def _command(self, value):
        self.device.write(self._byte_bytes(value, 0))
        if value in (CLEAR_DISPLAY, 0x02):
            self.sleep(.002)            # clear and home take about 1.6 ms

    def _characters(self, codes):
        self.device.write(b''.join(self._byte_bytes(code, REGISTER_SELECT) for code in codes))

    # -- interface of the display service ----------------------------------
    def open(self, *, adopt_existing=False):
        """Switch the LCD to 4-bit mode, load the own characters, clear it."""
        if self.opened:
            return
        try:
            self.device.open()
            self.sleep(.05)
            # Reach a known 8-bit state from any state, then switch to 4 bits.
            for nibble, pause in ((0x03, .0045), (0x03, .0045), (0x03, .00015), (0x02, .00015)):
                self.device.write(self._nibble_bytes(nibble, 0))
                self.sleep(pause)
            self._command(FUNCTION_4BIT_TWO_LINES)
            self._command(DISPLAY_OFF)
            self._command(CLEAR_DISPLAY)
            self._command(ENTRY_MODE_LEFT_TO_RIGHT)
            self._command(SET_CGRAM_ADDRESS)
            self._characters(custom_character_bytes())
            self._command(DISPLAY_ON_NO_CURSOR)
            self.shown_rows = [' ' * self.config.columns] * self.config.rows
            self.opened = True
        except BaseException:
            try:
                self.device.close()
            except Exception:
                pass
            raise

    def show(self, frame):
        """Write the rows of a CharacterFrame that differ from what is shown."""
        if not self.opened:
            raise RuntimeError('display not opened')
        validate_frame(self.capabilities, frame)
        encoded = [encode_row(line) for line in frame.lines]  # validate before any I/O
        for row, (line, codes) in enumerate(zip(frame.lines, encoded, strict=True)):
            if self.shown_rows[row] == line:
                continue
            self._command(SET_DDRAM_ADDRESS | ROW_ADDRESSES[row])
            self._characters(codes)
            self.shown_rows[row] = line

    def _write_light(self):
        # Any expander write sets the light bit; this one does not clock E.
        self.device.write(bytes((self._light_bit(),)))

    def set_contrast(self, value):
        """The contrast is the backpack's potentiometer: 0 switches the light off."""
        if type(value) is not int or not 0 <= value <= 255:
            raise ValueError('contrast must be an integer 0..255')
        if not self.opened:
            raise RuntimeError('display not opened')
        self.backlight_on = value > 0
        self._write_light()

    def set_display(self, is_on):
        """Standby: text and light off or on; the text stays in the LCD."""
        if not self.opened:
            raise RuntimeError('display not opened')
        self.backlight_on = bool(is_on)
        self._command(DISPLAY_ON_NO_CURSOR if is_on else DISPLAY_OFF)

    def close(self, *, blank=True):
        """Release the bus; ``blank=False`` leaves text and light as they are."""
        try:
            if blank and self.opened:
                self.backlight_on = False
                self._command(CLEAR_DISPLAY)
                self._command(DISPLAY_OFF)
        finally:
            self.opened = False
            self.device.close()

    def recover_once(self, frame, *, contrast=None):
        """Reinitialize and rewrite everything after an I2C error."""
        validate_frame(self.capabilities, frame)
        try:
            self.close(blank=False)
        except OSError:
            pass
        self.open()
        if contrast is not None:
            self.set_contrast(contrast)
        self.show(frame)


def blank_frame(config):
    """Empty rows for this size."""
    return CharacterFrame(tuple(' ' * config.columns for _ in range(config.rows)))
