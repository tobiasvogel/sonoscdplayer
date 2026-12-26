"""128x128 bounded-layout renderer (no hardware access).

Every text glyph is first drawn to an isolated, explicitly bounded viewport.
No glyph may paint a neighboring region, regardless of font metrics or Unicode.
"""
from pathlib import Path
from functools import lru_cache
from sonoscdplayer.system.package_paths import ASSETS
from PIL import Image, ImageDraw, ImageFont, ImageOps
from sonoscdplayer.ui.screens.model import DisplayModel
from sonoscdplayer.ui.renderers import theme as themes
from sonoscdplayer.ui.renderers.theme import ssd1327_gray
from sonoscdplayer.ui.menu.marquee import MARQUEE_CLOCK, Marquee
from sonoscdplayer.ui.displays.layout import DisplayProfile, show_cover
from sonoscdplayer.ui.i18n import Translator

SIZE=(128,128)
FONT_DIR=Path('/usr/share/fonts/truetype/dejavu')

HEADER=(0,14)
CONTENT=(15,98)
STATUS=(99,112)
DIVIDER_Y=113
# Menu lists (power, main/settings/network, speakers, languages): one look,
# three rows of 11 px text; long entries scroll when focused.
MENU_ROW_TOP=27
MENU_ROW_STEP=22
MENU_ROW_HEIGHT=19
MENU_TEXT_SIZE=11
MENU_VISIBLE_ROWS=3
FOOTER=(115,127)


@lru_cache(maxsize=8)
def _blank_disc(side):
    """Cache the packaged fallback at its display size, retaining alpha."""
    with Image.open(ASSETS / 'blank_disc.png') as source:
        return ImageOps.contain(source.convert('RGBA'), (side, side),
                                method=Image.Resampling.LANCZOS)


def font(size=9,bold=False):
    """The DejaVu font (bold or regular) in this size; raises RuntimeError if missing.

    Pillow's basic layout places every glyph on a whole pixel. libraqm (the
    default when installed) uses fractional positions, which crisp rendering
    rounds per glyph: gaps such as "W iedergabe" on a 128 px display. Drawing
    and measuring use this same font, so wrapping and scrolling stay exact.
    """
    name='DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf'
    try:
        if not (FONT_DIR/name).is_file():
            raise OSError('required Unicode TrueType font unavailable')
        return ImageFont.truetype(str(FONT_DIR/name),size,layout_engine=ImageFont.Layout.BASIC)
    except OSError as exc:
        raise RuntimeError(
            'DejaVuSans fonts are required for Unicode text (e.g. Gästezimmer, Küche, Drücken). '
            'Install the system package fonts-dejavu-core; refusing Pillow fallback font.'
        ) from exc

def wrap_lines(text, fnt, width, max_lines=2):
    """``text`` in at most ``max_lines`` lines of ``width`` pixels.

    Breaks between words; a word wider than a line is split. What does not
    fit ends the last line with an ellipsis.
    """
    measure = ImageDraw.Draw(Image.new('L', (1, 1)))

    def fits(value):
        left, _, right, _ = measure.textbbox((0, 0), value, font=fnt)
        return right - left <= width
    words = str(text).split()
    lines, current = [], ''
    while words and len(lines) < max_lines:
        candidate = f'{current} {words[0]}'.strip()
        if fits(candidate):
            current = candidate
            words.pop(0)
            continue
        if not current:                       # one word wider than the line
            cut = len(words[0]) - 1
            while cut > 1 and not fits(words[0][:cut]):
                cut -= 1
            current, words[0] = words[0][:cut], words[0][cut:]
        lines.append(current)
        current = ''
    if current and len(lines) < max_lines:
        lines.append(current)
        current = ''
    if words or current:
        last = lines[-1]
        while last and not fits(last + '…'):
            last = last[:-1].rstrip()
        lines[-1] = last + '…'
    return lines


class Renderer:
    """Draws the screens of the 128x128 SSD1327 OLED (idle, playback, speaker menu)."""
    def __init__(self,theme=None,*,cover_mode='auto',display_profile=DisplayProfile(),language='de',use_antialiasing=False):
        self.theme=theme if theme is not None else themes.current()
        self.marquee=Marquee()
        self.translator=Translator(language)
        self.translate=self.translator.translate
        self.cover_enabled=show_cover(cover_mode,display_profile)
        self.use_antialiasing=use_antialiasing

    def text(self,canvas,xy,value,*,fill,size=9,bold=False,width=None,height=None,time=None,scroll=False,antialias=None):
        """Draw top-ink-aligned text, clipped to an explicit rectangular viewport.

        With scroll=True, text wider than its viewport runs as a marquee. Without
        an explicit ``time`` the shared MARQUEE_CLOCK animates it automatically.
        """
        if value is None or value=='': return
        x,y=xy
        if width is None: width=128-x
        if height is None: height=size+4
        if not (0<=x<128 and 0<=y<128 and 0<width<=128-x and 0<height<=128-y):
            raise ValueError('text viewport is outside 128x128 canvas')
        text_font=font(size,bold)
        label=str(value)
        mask=Image.new('RGBA',(width,height),(0,0,0,0))
        draw=ImageDraw.Draw(mask)
        draw.fontmode='L' if (self.use_antialiasing if antialias is None else antialias) else '1'
        bbox=draw.textbbox((0,0),label,font=text_font)
        ink_width=max(0,bbox[2]-bbox[0]); ink_height=max(0,bbox[3]-bbox[1])
        ink_top=max(0,(height-ink_height)//2)
        if scroll and time is None:
            time=MARQUEE_CLOCK.elapsed((x,y,width,height,size,bold,label),
                                       overflows=ink_width>width)
        shift=self.marquee.offset(ink_width,width,time) if scroll else 0
        draw.text((-bbox[0]-shift,ink_top-bbox[1]),label,font=text_font,fill=fill)
        canvas.paste(mask,(x,y),mask)

    def cover(self,canvas,path,x=4,y=17,side=36):
        """Draw the cover image (or a placeholder) at the given position."""
        if path and Path(path).is_file():
            with Image.open(path) as source:
                thumb=ImageOps.fit(source.convert('RGB'),(side,side),method=Image.Resampling.LANCZOS)
            canvas.paste(thumb,(x,y))
        else:
            # Inset the bare disc; actual album covers keep the full field.
            thumb=_blank_disc(max(1, side*5//6))
            canvas.paste(thumb,(x+(side-thumb.width)//2,y+(side-thumb.height)//2),thumb)

    def menu_window(self,count,focus):
        """Indexes of the visible rows; the focused row stays visible."""
        first=max(0,min(max(0,count-MENU_VISIBLE_ROWS),focus-1))
        return range(first,min(count,first+MENU_VISIBLE_ROWS))

    def menu_row(self,canvas,slot,label,*,selected,marker=None):
        """Draw one menu row in visible position ``slot`` (0..2)."""
        theme=self.theme
        y=MENU_ROW_TOP+slot*MENU_ROW_STEP
        if selected:
            ImageDraw.Draw(canvas).rounded_rectangle((4,y,123,y+MENU_ROW_HEIGHT),radius=3,fill=theme.accent)
        col=theme.selection_text if selected else theme.primary
        if marker is None:
            self.text(canvas,(10,y+3),label,fill=col,size=MENU_TEXT_SIZE,bold=selected,
                      width=110,height=15,scroll=selected)
        else:
            self.text(canvas,(8,y+3),marker,fill=col,size=MENU_TEXT_SIZE,width=14,height=15)
            self.text(canvas,(26,y+3),label,fill=col,size=MENU_TEXT_SIZE,bold=selected,
                      width=96,height=15,scroll=selected)

    def shell(self,canvas,heading):
        """Draw the header bar with ``heading``."""
        draw=ImageDraw.Draw(canvas)
        draw.rectangle((0,HEADER[0],127,HEADER[1]-1),fill=self.theme.surface)
        self.text(canvas,(5,1),heading,fill=self.theme.primary,size=9,bold=True,width=118,height=11)
        draw.line((4,14,123,14),fill=self.theme.muted)

    def bottom(self,canvas,*,status,footer,status_fill=None,elapsed=None):
        """Status (99-111), separator (113), footer (115-126) never overlap."""
        theme=self.theme
        self.text(canvas,(5,100),status,fill=status_fill or theme.secondary,size=9,width=118,
                  height=11,time=elapsed,scroll=True,antialias=self.use_antialiasing)
        draw=ImageDraw.Draw(canvas)
        draw.line((4,DIVIDER_Y,123,DIVIDER_Y),fill=theme.muted)
        draw.rectangle((0,114,127,126),fill=theme.surface)
        self.text(canvas,(5,115),footer,fill=theme.secondary,size=9,width=118,height=12,
                  time=elapsed,scroll=True,antialias=self.use_antialiasing)

    def render(self,model:DisplayModel,*,elapsed=None,grayscale=False):
        """The DisplayModel as image (grayscale for the OLED if requested)."""
        canvas=Image.new('RGB',SIZE,self.theme.background)
        if model.screen=='menu': self.menu(canvas,model,elapsed)
        elif model.screen=='playback': self.playback(canvas,model,elapsed)
        elif model.screen=='idle': self.idle(canvas,model,elapsed)
        else: raise ValueError('unknown screen')
        return ssd1327_gray(canvas) if grayscale else canvas

    def idle(self,canvas,model,elapsed):
        """Draw the idle screen (disc, track count, selected speaker)."""
        theme=self.theme;draw=ImageDraw.Draw(canvas)
        phase_key = {'STARTING':'header.starting', 'STOPPED':'header.stopped',
                     'ERROR':'header.error'}.get(model.disc_phase)
        self.shell(canvas,self.translate(phase_key) if phase_key else
                   self.translate('header.disc') if model.disc_present else self.translate('header.no_disc'))
        if not model.disc_present:
            self.text(canvas,(10,53),self.translate('status.no_disc'),fill=theme.secondary,size=10,width=110,height=14)
            status = self.translate('status.error') if model.disc_phase == 'ERROR' else self.translate('status.ready')
            self.bottom(canvas,status=status,footer=self.translate('footer.open_menu'))
            return
        if self.cover_enabled:
            self.cover(canvas,model.cover)
            self.text(canvas,(44,18),model.album or self.translate('label.audio_cd'),fill=theme.primary,bold=True,size=9,width=80,height=12,time=elapsed,scroll=True)
            self.text(canvas,(44,32),model.artist or self.translate('label.unknown_artist'),fill=theme.secondary,size=9,width=80,height=11,time=elapsed,scroll=True)
            self.text(canvas,(44,45),self.translate('label.tracks',count=model.track_count or '?'),fill=theme.muted,size=9,width=80,height=11)
        else:
            self.text(canvas,(6,18),model.album or self.translate('label.audio_cd'),fill=theme.primary,bold=True,size=12,width=116,height=17,time=elapsed,scroll=True)
            self.text(canvas,(6,35),model.artist or self.translate('label.unknown_artist'),fill=theme.secondary,size=10,width=116,height=12,time=elapsed,scroll=True)
            self.text(canvas,(6,48),self.translate('label.tracks',count=model.track_count or '?'),fill=theme.muted,size=9,width=116,height=11)
        draw.line((5,59,123,59),fill=theme.muted)
        # The selected track (NEXT/PREVIOUS while stopped), not always track 1.
        number = model.track if isinstance(model.track, int) and model.track > 0 else 1
        self.text(canvas,(6,65),f'{number:02d}',fill=theme.accent,size=11,bold=True,width=19,
                  height=15)
        # Stopped: no scrolling and no time, so a long title wraps into the
        # free line below (two lines at most, ellipsis after that).
        title = model.title or self.translate('label.track',number=number)
        for row, line in enumerate(wrap_lines(title, font(11, True), 96)):
            self.text(canvas,(28,65+16*row),line,fill=theme.primary,size=11,bold=True,width=96,height=15,scroll=False)
        if model.disc_phase == 'STARTING':
            status = self.translate('status.starting')
        elif model.disc_phase == 'ERROR':
            status = self.translate('status.error')
        elif model.disc_phase == 'STOPPED':
            status = self.translate('status.stopped')
        else:
            status = (self.translate('status.ready') if model.speaker
                      else self.translate('status.choose_target'))
        # After a player error PLAY tries again and STOP clears it.
        footer = self.translate('footer.error_retry') if model.disc_phase == 'ERROR' else self.translate('footer.open_menu')
        self.bottom(canvas,status=status,footer=footer,
                    status_fill=theme.playing if model.speaker else theme.warning)

    def playback(self,canvas,model,elapsed):
        """Draw the playback screen (title, artist, progress)."""
        theme=self.theme;draw=ImageDraw.Draw(canvas)
        self.shell(canvas,self.translate('header.pause') if model.playback=='paused' else self.translate('header.playing'))
        # Compilation: the track's own artist says more than the album name.
        second = model.track_artist or model.album or self.translate('label.audio_cd')
        if self.cover_enabled:
            self.cover(canvas,model.cover)
            self.text(canvas,(44,16),f'{model.track:02d}/{model.track_count:02d}',fill=theme.accent,size=9,bold=True,width=80,height=11)
            self.text(canvas,(44,29),model.title or self.translate('label.track',number=model.track),fill=theme.primary,size=9,bold=True,width=80,height=12,time=elapsed,scroll=True)
            self.text(canvas,(44,43),second,fill=theme.secondary,size=9,width=80,height=11,time=elapsed,scroll=True)
        else:
            self.text(canvas,(6,16),f'{model.track:02d}/{model.track_count:02d}',fill=theme.accent,size=10,bold=True,width=116,height=13)
            self.text(canvas,(6,30),model.title or self.translate('label.track',number=model.track),fill=theme.primary,size=12,bold=True,width=116,height=16,time=elapsed,scroll=True)
            self.text(canvas,(6,47),second,fill=theme.secondary,size=9,width=116,height=11,time=elapsed,scroll=True)
        draw.line((5,59,123,59),fill=theme.muted)
        def format_minutes_seconds(seconds):
            return '--:--' if seconds is None else f'{seconds//60:02d}:{seconds%60:02d}'
        self.text(canvas,(5,65),format_minutes_seconds(model.elapsed_seconds),fill=theme.primary,size=10,bold=True,width=47,height=15)
        self.text(canvas,(93,65),format_minutes_seconds(model.duration_seconds),fill=theme.secondary,size=9,width=31,height=15)
        draw.rectangle((6,84,122,87),fill=theme.surface)
        if model.elapsed_seconds is not None and model.duration_seconds and model.duration_seconds>0:
            progress=max(0,min(1,model.elapsed_seconds/model.duration_seconds))
            draw.rectangle((6,84,6+int(116*progress),87),fill=theme.playing)
        self.bottom(canvas,status=model.speaker or self.translate('status.paused' if model.playback=='paused' else 'status.playing'),footer=self.translate('footer.open_menu'))

    def menu(self,canvas,model,elapsed):
        """Draw the speaker list."""
        theme=self.theme; draw=ImageDraw.Draw(canvas)
        self.shell(canvas,self.translate('header.speakers'))
        self.text(canvas,(6,16),self.translate('menu.choose_target'),fill=theme.secondary,size=8,width=116,height=10)
        count=len(model.speakers)
        if not count:
            label=self.translate('menu.choose_target') if model.speakers_searching else self.translate('status.no_targets')
            self.text(canvas,(8,45),label,fill=theme.secondary,size=9,width=112,height=30)
        else:
            top=max(0,min(max(0,count-4),model.focus_index-1))
            for local_index in range(4):
                index=top+local_index
                if index>=count: break
                y=27+local_index*18
                focused=index==model.focus_index
                selected=(index in model.checked_indices if model.checkbox_mode
                          else index==model.selected_index)
                if focused:
                    draw.rounded_rectangle((4,y,123,y+15),radius=2,fill=theme.accent)
                color=theme.selection_text if focused else theme.primary
                self.text(canvas,(8,y+1),model.speakers[index],fill=color,size=9,
                          bold=focused,width=99,height=14,time=elapsed,scroll=focused)
                if model.checkbox_mode:
                    # A visible checkbox for every row, distinct from focus.
                    draw.rectangle((109,y+3,120,y+13),outline=color,width=1)
                    if selected:
                        self.text(canvas,(110,y+2),'✓',fill=color,size=9,bold=True,
                                  width=11,height=12)
                elif selected:
                    self.text(canvas,(111,y+1),'✓',fill=color,size=9,bold=True,
                              width=12,height=14)
        if model.checkbox_mode:
            # No false claim of an acknowledged target from draft checkboxes.
            self.bottom(canvas,
                        status=self.translate('status.marked_short',
                                              count=len(model.checked_indices)),
                        footer=self.translate('footer.turn_press'))
        else:
            current=(model.speakers[model.selected_index] if model.selected_index is not None
                     and 0<=model.selected_index<count else self.translate('status.no_speaker'))
            self.bottom(canvas,status=self.translate('status.current',name=current),
                        footer=self.translate('footer.turn_press'))
