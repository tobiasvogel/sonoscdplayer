"""Standard theme preview: the same screens with the same example data.

Every theme is drawn as one sheet with the same layout, so themes can be
compared side by side: the colors of the roles, eight screens as a color
display shows them and the same screens as the grayscale SSD1327 shows them.
Example data only; nothing here talks to the player, Sonos or the display.
"""
from __future__ import annotations

from dataclasses import fields, replace

from PIL import Image, ImageDraw

from sonoscdplayer.ui.renderers import theme as themes

COLUMNS = 4
GAP = 8
MARGIN = 12
SCREEN = 128


def screens(theme, *, language='en'):
    """``[(caption, RGB image)]``: the standard screens drawn with ``theme``."""
    from sonoscdplayer.ui.i18n import Translator
    from sonoscdplayer.ui.menu.navigation_pages import NavigationRenderer
    from sonoscdplayer.ui.notices.notice import Notice
    from sonoscdplayer.ui.notices.render import NoticeRenderer
    from sonoscdplayer.ui.renderers.oled_128 import Renderer
    from sonoscdplayer.ui.renderers.oled_128_screens import render_screen
    from sonoscdplayer.ui.renderers.oled_128_speakers import MultiRenderer
    from sonoscdplayer.ui.screens.model import DisplayModel
    from sonoscdplayer.ui.screens.semantic_screen import ScreenItem, SemanticScreen
    from sonoscdplayer.ui.screens.semantic_views import (navigation_screen, power_menu_screen,
                                                         volume_screen)
    translate = Translator(language).translate
    status = Renderer(theme, cover_mode='off', language=language)
    multi = MultiRenderer(theme, cover_mode='off', language=language)
    nav = NavigationRenderer(theme, language=language)
    notices = NoticeRenderer(theme)

    def menu(screen):
        return render_screen(screen, renderer=multi, navigation_renderer=nav,
                             notice_renderer=notices, gray=False)

    disc = DisplayModel(album='Example Album', artist='Example Artist', title='A New Day',
                        track=3, track_count=12, speaker='Living Room',
                        elapsed_seconds=83, duration_seconds=245)
    speakers = SemanticScreen(
        'menu', screen_name='targets', heading=translate('menu.targets'),
        subheading=translate('status.targets', selected=2, total=3),
        status=translate('status.no_changes'), footer=translate('footer.mark'),
        items=(ScreenItem('living', 'Living Room', selected=True),
               ScreenItem('kitchen', 'Kitchen', selected=True, focused=True),
               ScreenItem('office', 'Office'),
               ScreenItem('menu.review', translate('menu.review'), intent='review_target'),
               ScreenItem('menu.back', translate('menu.back'), intent='back')))
    return [
        ('Stopped', status.render(replace(disc, disc_phase='STOPPED'), elapsed=0)),
        ('Playing', status.render(replace(disc, screen='playback', playback='playing'),
                                  elapsed=0)),
        ('Main menu', menu(navigation_screen('main', 0, language=language))),
        ('Speakers', menu(speakers)),
        ('Volume', menu(volume_screen(35, language=language))),
        ('Power', menu(power_menu_screen(1, language=language))),
        ('Success', notices.render(Notice('status.target_accepted', severity='success'),
                                   language=language)),
        ('Warning', notices.render(Notice('status.scan_none', severity='warning'),
                                   language=language)),
    ]


def _font(size, bold=False):
    from sonoscdplayer.ui.renderers.oled_128 import font
    return font(size, bold)


def _grid(draw, sheet, images, top, scale, *, gray):
    size = SCREEN * scale
    caption = _font(11)
    for index, (name, image) in enumerate(images):
        x = MARGIN + (index % COLUMNS) * (size + GAP)
        y = top + (index // COLUMNS) * (size + GAP + 16)
        picture = themes.ssd1327_gray(image).convert('RGB') if gray else image
        sheet.paste(picture.resize((size, size), Image.NEAREST), (x, y))
        draw.text((x, y + size + 2), name, font=caption, fill='#BBBBBB')
    rows = (len(images) + COLUMNS - 1) // COLUMNS
    return top + rows * (size + GAP + 16)


def sheet(theme, *, title, key='', language='en', scale=2):
    """One comparable PNG page for ``theme`` (a PIL image)."""
    images = screens(theme, language=language)
    size = SCREEN * scale
    width = 2 * MARGIN + COLUMNS * size + (COLUMNS - 1) * GAP
    roles = [role_field.name for role_field in fields(theme)]
    swatch_height = 58
    rows = (len(images) + COLUMNS - 1) // COLUMNS
    height = (MARGIN + 30 + swatch_height + 2 * (24 + rows * (size + GAP + 16)) + 24 + MARGIN)
    page = Image.new('RGB', (width, height), '#1E1E1E')
    draw = ImageDraw.Draw(page)
    heading = f'{title} ({key})' if key and key != title else title
    draw.text((MARGIN, MARGIN), heading, font=_font(16, True), fill='#F0F0F0')
    y = MARGIN + 30
    box = (width - 2 * MARGIN - (len(roles) - 1) * 4) // len(roles)
    small = _font(9)
    for index, role in enumerate(roles):
        x = MARGIN + index * (box + 4)
        color = getattr(theme, role)
        draw.rectangle((x, y, x + box - 1, y + 24), fill=color, outline='#555555')
        draw.text((x, y + 28), role.replace('_', ' '), font=small, fill='#CCCCCC')
        draw.text((x, y + 40), f'{color}  ·  {themes.gray_level(color)}/15', font=small,
                  fill='#999999')
    y += swatch_height
    label = _font(12, True)
    draw.text((MARGIN, y + 4), 'Color display (SSD1351, ST7735S)', font=label, fill='#F0F0F0')
    y = _grid(draw, page, images, y + 24, scale, gray=False)
    draw.text((MARGIN, y + 4), 'Grayscale display (SSD1327, 16 steps)', font=label,
              fill='#F0F0F0')
    y = _grid(draw, page, images, y + 24, scale, gray=True)
    conflicts = themes.gray_conflicts(theme)
    note = ('SSD1327: ' + '; '.join(
                f'{first_role} / {second_role} nearly the same gray ({first_step}, {second_step})'
                for first_role, second_role, first_step, second_step in conflicts)
            if conflicts else 'SSD1327: all text stands out from its background.')
    draw.text((MARGIN, y + 4), note, font=small, fill='#E7AE67' if conflicts else '#888888')
    return page
