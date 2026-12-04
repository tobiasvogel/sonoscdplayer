"""Localized cold display change instructions, without hardware or state I/O.

The wait screens may remain visible after poweroff, but never certify that
poweroff has completed. A late systemd hook is not proof of safe unplugging.
The coordinator must choose the phase, ensure the matching controller is
still attached, and never issue display writes after quiescence.
"""
from PIL import Image, ImageDraw

from sonoscdplayer.ui.i18n import Translator
from sonoscdplayer.ui.renderers.oled_128_confirmation import _text

PHASES = ('prepare', 'swap_wait', 'rollback', 'return_wait', 'confirmed')


def render_display_change(phase, *, color, language='de'):
    """Return a static 128x128 RGB or grayscale instruction image.

    A confirmed screen is only appropriate after the durable commit, not
    merely after a passed visual test. No phase declares storage safe.
    """
    if phase not in PHASES or type(color) is not bool:
        raise ValueError('invalid display change screen')
    tr = Translator(language).tr
    image = Image.new('RGB', (128, 128), 'black')
    draw = ImageDraw.Draw(image)
    _text(image, (3, 2, 122, 15), tr('displaychange.' + phase + '.title'),
          size=12, bold=True)
    draw.line((4, 19, 123, 19), fill='white')
    # Small monochrome icons cannot be mistaken for a green safe-to-unplug
    # signal. The complete instructions below remain the primary message.
    if phase == 'confirmed':
        draw.ellipse((49, 24, 79, 54), outline='white', width=2)
        draw.line((55, 39, 61, 45, 73, 33), fill='white', width=3)
    elif phase in ('prepare', 'rollback'):
        draw.arc((49, 24, 79, 54), 35, 325, fill='white', width=2)
        draw.line((77, 25, 77, 33, 69, 33), fill='white', width=2)
    else:
        draw.rectangle((48, 24, 80, 48), outline='white', width=2)
        draw.line((64, 49, 64, 53), fill='white', width=2)
        draw.line((55, 54, 73, 54), fill='white', width=2)
    for index in range(1, 5):
        _text(image, (3, 57 + (index - 1) * 17, 122, 16),
              tr(f'displaychange.{phase}.line{index}'), size=11,
              bold=(index == 4 if phase not in ('swap_wait', 'return_wait')
                    else index in (1, 2)))
    return image if color else image.convert('L')
