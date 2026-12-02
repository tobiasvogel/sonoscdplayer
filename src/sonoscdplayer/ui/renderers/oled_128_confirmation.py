"""Render the semantic display confirmation on a 128x128 canvas.

No GPIO or service access. Test swatches deliberately bypass the UI palette.
The trusted trial adapter must set a fixed readable contrast, disable ambient
adjustment, and serialize presentation and fresh local input samples.
"""
from PIL import Image, ImageDraw

from sonoscdplayer.ui.display_confirmation import ConfirmationView
from sonoscdplayer.ui.i18n import Translator
from sonoscdplayer.ui.renderers.oled_128 import font

SIZE = (128, 128)
COLORS = {'red': '#ff0000', 'green': '#00ff00', 'blue': '#0000ff',
          'yellow': '#ffff00'}
OPTION_BOXES = ((4, 57, 62, 80), (65, 57, 123, 80),
                (4, 83, 62, 106), (65, 83, 123, 106))
GRAY_BOXES = ((4, 38, 62, 70), (65, 38, 123, 70),
              (4, 73, 62, 105), (65, 73, 123, 105))


def _text(image, box, label, *, size=11, bold=False):
    """Fit a whole label in its own viewport; never scroll or truncate a prompt."""
    x, y, width, height = box
    tile = Image.new('RGB', (width, height), 'black')
    draw = ImageDraw.Draw(tile)
    draw.fontmode = '1'
    for candidate in range(size, 7, -1):
        face = font(candidate, bold)
        left, top, right, bottom = draw.textbbox((0, 0), label, font=face)
        if right - left <= width and bottom - top <= height:
            draw.text(((width - right + left) // 2 - left,
                       (height - bottom + top) // 2 - top), label,
                      font=face, fill='white')
            image.paste(tile, (x, y))
            return
    raise ValueError('display confirmation text does not fit')


def remaining_seconds(deadline_ns, now_ns):
    """Ceiling of the remaining time; this is presentation, not a timer reset."""
    if any(type(value) is not int or not 0 <= value < 2**63
           for value in (deadline_ns, now_ns)):
        raise ValueError('invalid boot-relative time')
    return max(0, (deadline_ns - now_ns + 999_999_999) // 1_000_000_000)


def render_confirmation(view, *, color, seconds, language='de'):
    """Return RGB or quantization-safe L pixels without acknowledging a frame."""
    if not isinstance(view, ConfirmationView) or type(color) is not bool:
        raise ValueError('invalid display confirmation view')
    if type(seconds) is not int or seconds < 0:
        raise ValueError('invalid remaining seconds')
    tr = Translator(language).tr
    image = Image.new('RGB', SIZE, 'black')
    draw = ImageDraw.Draw(image)
    _text(image, (2, 1, 124, 13), tr('displaytest.title'), size=11, bold=True)
    draw.line((3, 15, 124, 15), fill='white')
    if view.status != 'pending':
        if view.status not in ('passed', 'failed', 'timed_out'):
            raise ValueError('unknown display confirmation status')
        _text(image, (3, 41, 122, 20), tr('displaytest.' + view.status), bold=True)
        # Do not claim rollback or permanent installation has completed.
        _text(image, (3, 65, 122, 18), tr('displaytest.wait'))
        return image if color else image.convert('L')
    task = view.challenge
    if task is None or len(task.options) != 4 or view.step not in (1, 2):
        raise ValueError('invalid display confirmation challenge')
    if view.selection is not None and (type(view.selection) is not int or
                                       not 0 <= view.selection < 4):
        raise ValueError('invalid display confirmation selection')
    _text(image, (3, 17, 122, 12), f'{view.step}/2   |   {seconds} s', size=10)
    if color:
        if (task.prompt != 'identify_color' or task.swatch not in ('red', 'blue')
                or set(task.options) != set(COLORS)):
            raise ValueError('invalid color challenge')
        draw.rectangle((4, 31, 123, 43), fill=COLORS[task.swatch])
        _text(image, (3, 44, 122, 12), tr('displaytest.identify_color'), size=10)
        for i, (box, option) in enumerate(zip(OPTION_BOXES, task.options)):
            x0, y0, x1, y1 = box
            draw.rectangle(box, outline='white', width=2 if view.selection == i else 1)
            _text(image, (x0 + 3, y0 + 3, x1 - x0 - 5, y1 - y0 - 5),
                  tr('displaytest.color.' + option), bold=view.selection == i)
    else:
        if (task.prompt not in ('brightest', 'darkest') or task.swatch is not None
                or set(task.options) != {51, 119, 187, 255}):
            raise ValueError('invalid grayscale challenge')
        _text(image, (2, 29, 124, 9), tr('displaytest.' + task.prompt), size=10)
        for i, (box, level) in enumerate(zip(GRAY_BOXES, task.options)):
            x0, y0, x1, y1 = box
            draw.rectangle(box, outline='white', width=2 if view.selection == i else 1)
            draw.rectangle((x0 + 4, y0 + 4, x1 - 4, y1 - 4), fill=(level,) * 3)
    draw.line((3, 110, 124, 110), fill='white')
    _text(image, (2, 113, 124, 13), tr('displaytest.encoder'), size=10)
    return image if color else image.convert('L')


def present_confirmation(session, *, color, language, show_image, clock_ns):
    """Render and acknowledge only an explicitly successful physical output.

    show_image must return True only after actual output, never on dry-run or
    after silently swallowing an error. The adapter supplies CLOCK_BOOTTIME
    and serializes calls with encoder sampling. It must present each revision
    and may refresh the countdown without changing that revision.
    """
    now = clock_ns()
    view = session.tick(now)
    image = render_confirmation(view, color=color, language=language,
                                seconds=remaining_seconds(session.deadline_ns, now))
    if show_image(image) is not True:
        raise OSError('display confirmation frame was not presented')
    return session.presented(view.revision, now_ns=clock_ns())
