"""128x128 Modern Hi-Fi multi-target checkbox selection menu."""
from PIL import Image,ImageDraw
from sonoscdplayer.ui.renderers.oled_128 import Renderer,font
from sonoscdplayer.ui.renderers.theme import ssd1327_gray

def text_width(value,size,bold=True):
    """Width of ``value`` in pixels with the menu font."""
    box=ImageDraw.Draw(Image.new('L',(1,1))).textbbox((0,0),value,font=font(size,bold))
    return box[2]-box[0]


def fit_size(value,width,size,minimum=8):
    """Largest font size <= size at which value fits (else minimum, scrolling)."""
    while size>minimum and text_width(value,size)>width:
        size-=1
    return size


def wrap_lines(value,width,size,*,max_lines=4):
    """Word-wrap for short centred messages; an overlong word scrolls in its line."""
    lines=[]
    for word in value.split():
        if lines and text_width(lines[-1]+' '+word,size)<=width:
            lines[-1]+=' '+word
        elif lines and word in ('…','...'):
            # never leave the ellipsis alone: take the last word along
            head,_,last=lines[-1].rpartition(' ')
            if head:
                lines[-1]=head
                lines.append(last+' '+word)
            else:
                lines[-1]+=' '+word
        else:
            lines.append(word)
    if len(lines)>max_lines:
        lines=lines[:max_lines-1]+[' '.join(lines[max_lines-1:])]
    return lines


class MultiRenderer(Renderer):
    """Draws the speaker selection list with checkboxes."""
    def multi_pixels(self, heading, subheading, labels, marks, focus, *,
                     placeholder='', status='', footer='', gray=False):
        """Speaker list from translated texts (one mark per row)."""
        theme=self.theme
        image=Image.new('RGB',(128,128),theme.background)
        self.shell(image,heading)
        self.text(image,(6,16),subheading,fill=theme.secondary,size=8,width=116,height=10)
        if placeholder:
            # Below the two rows (apply/back) that remain without speakers.
            self.text(image,(7,74),placeholder,fill=theme.secondary,size=9,width=115,height=15)
        for slot,row_index in enumerate(self.menu_window(len(labels),focus)):
            self.menu_row(image,slot,labels[row_index],selected=row_index==focus,
                          marker=marks[row_index])
        self.bottom(image,status=status,footer=footer)
        return ssd1327_gray(image) if gray else image

    def render_multi(self,state,*,gray=False,searching=False):
        """Speaker list from the live MultiSelection."""
        from sonoscdplayer.ui.screens.semantic_views import speaker_selection_screen
        from sonoscdplayer.ui.renderers.oled_128_screens import render_screen
        screen=speaker_selection_screen(state,language=self.translator.language,
                                        searching=searching)
        return render_screen(screen,renderer=self,gray=gray)

    def render_volume(self,level,*,gray=False):
        """Short volume overlay: big number and a 0..100 bar."""
        theme=self.theme
        image=Image.new('RGB',(128,128),theme.background)
        self.shell(image,self.translate('menu.volume'))
        draw=ImageDraw.Draw(image)
        level=max(0,min(100,int(level)))
        self.text(image,(8,30),str(level),fill=theme.primary,size=28,bold=True,width=112,height=34)
        draw.rounded_rectangle((8,74,119,86),radius=3,outline=theme.muted)
        if level:
            draw.rounded_rectangle((10,76,10+round(107*level/100),84),radius=2,fill=theme.accent)
        return ssd1327_gray(image) if gray else image

    def render_netsetup(self,snap,*,gray=False,footer=None):
        """WLAN setup: hotspot name, password and address, or progress."""
        theme=self.theme
        image=Image.new('RGB',(128,128),theme.background)
        self.shell(image,self.translate('netsetup.title'))
        if snap.state=='hotspot':
            self.text(image,(5,18),self.translate('netsetup.network'),fill=theme.secondary,size=8,width=118,height=10)
            self.text(image,(5,28),snap.hotspot_ssid,fill=theme.primary,size=fit_size(snap.hotspot_ssid,118,10),bold=True,width=118,height=13,scroll=True)
            self.text(image,(5,44),self.translate('netsetup.password'),fill=theme.secondary,size=8,width=118,height=10)
            self.text(image,(5,54),snap.password,fill=theme.primary,size=13,bold=True,width=118,height=16)
            self.text(image,(5,73),self.translate('netsetup.open'),fill=theme.secondary,size=8,width=118,height=10)
            self.text(image,(5,83),snap.url.replace('http://',''),fill=theme.primary,size=10,bold=True,width=118,height=13,scroll=True)
            if snap.error=='connect_failed':
                status,fill=self.translate('netsetup.failed'),theme.warning
            else:
                status,fill=self.translate('netsetup.remaining',minutes=max(1,(snap.remaining+59)//60)),None
            self.bottom(image,status=status,footer=footer or self.translate('netsetup.cancel_hint'),status_fill=fill)
        else:
            message={
                'preparing':self.translate('netsetup.preparing'),
                'scanning':self.translate('netsetup.scanning'),
                'connecting':self.translate('netsetup.connecting',ssid=snap.network_ssid),
                'connected':self.translate('netsetup.connected',ssid=snap.network_ssid),
                'unavailable':self.translate('netsetup.no_wifi' if snap.error=='no_wifi' else 'netsetup.hotspot_failed'),
            }.get(snap.state,'')
            fill=theme.warning if snap.state=='unavailable' else theme.primary
            lines=wrap_lines(message,116,11,max_lines=4)
            top=64-len(lines)*7
            for row,line in enumerate(lines):
                self.text(image,(6,top+row*14),line,fill=fill,size=11,bold=True,width=116,height=14,scroll=True)
            self.bottom(image,status='',footer=self.translate('netsetup.cancel_hint') if snap.state in ('preparing','scanning') else '')
        return ssd1327_gray(image) if gray else image

    def render_wifi_list(self,networks,saved,focus,*,notice='',gray=False):
        """On-device WLAN choice: found networks, hidden network, back."""
        theme=self.theme
        image=Image.new('RGB',(128,128),theme.background)
        self.shell(image,self.translate('netsetup.choose'))
        rows=[(network.ssid,'✓' if network.ssid in saved else '') for network in networks]
        rows+=[(self.translate('netsetup.rescan'),'↻'),(self.translate('netsetup.hidden'),'+'),(self.translate('netsetup.back_hotspot'),'<')]
        if not networks:
            self.text(image,(6,16),self.translate('netsetup.none_found'),fill=theme.secondary,size=8,width=116,height=10)
        for slot,index in enumerate(self.menu_window(len(rows),focus)):
            label,mark=rows[index]
            self.menu_row(image,slot,label,selected=index==focus,marker=mark)
        if notice:
            status,fill=self.translate(notice),theme.warning
        elif focus<len(networks):
            network=networks[focus]
            kind='saved' if network.ssid in saved else ('secure' if network.secure else 'open')
            status,fill=self.translate('netsetup.detail',signal=network.signal,kind=self.translate('netsetup.kind.'+kind)),None
        else:
            status,fill='',None
        self.bottom(image,status=status,footer=self.translate('footer.select'),status_fill=fill)
        return ssd1327_gray(image) if gray else image

    def power_pixels(self, heading, labels, focus, *, status, footer, gray=False):
        """POWER menu from translated texts: back / standby / power off / restart."""
        theme=self.theme
        image=Image.new('RGB',(128,128),theme.background)
        self.shell(image,heading)
        marks=('<','☾','×','↻')
        for slot,row_index in enumerate(self.menu_window(len(labels),focus)):
            self.menu_row(image,slot,labels[row_index],selected=row_index==focus,
                          marker=marks[row_index])
        self.bottom(image,status=status,footer=footer)
        return ssd1327_gray(image) if gray else image

    def render_power(self,focus,notice='',*,gray=False):
        """POWER menu. ``notice`` is a locale key."""
        from sonoscdplayer.ui.screens.semantic_views import power_menu_screen
        from sonoscdplayer.ui.renderers.oled_128_screens import render_screen
        screen=power_menu_screen(focus,notice=notice,language=self.translator.language)
        return render_screen(screen,renderer=self,gray=gray)

    def language_pixels(self, heading, labels, focus, *, status, footer):
        """Language picker (unquantized, as the OLED has always drawn it)."""
        theme=self.theme
        image=Image.new('RGB',(128,128),theme.background)
        self.shell(image,heading)
        # 128px OLED: keep focused language visible even with many files.
        for slot,index in enumerate(self.menu_window(len(labels),focus)):
            self.menu_row(image,slot,labels[index],selected=index==focus)
        self.bottom(image,status=status,footer=footer)
        return image
