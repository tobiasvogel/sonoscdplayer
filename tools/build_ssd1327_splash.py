#!/usr/bin/env python3
"""Convert PNG into Raspberry Pi splashasm source for project SSD1327 SPI pinout."""
import argparse
from pathlib import Path
from PIL import Image, ImageOps
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from sonoscdplayer.hardware.displays.pins import DisplayPins, load_display_pins

INIT=[(0xfd,0x12),(0xae,),(0x15,0,63),(0x75,0,127),
      (0x81,128),(0xa0,0x51),(0xa1,0),(0xa2,0),(0xa4,),
      (0xa8,127),(0xab,1),(0xb1,0x11),(0xb3,0),(0xb9,),
      (0xbc,0x08),(0xbe,0x07),(0xb6,1),(0xd5,0x62),(0xaf,)]

def to_frame(image):
    if not 1 <= image.width <= 4096 or not 1 <= image.height <= 4096:
        raise ValueError('invalid input size')
    rgba=image.convert('RGBA')
    black_background=Image.new('RGBA',rgba.size,(0,0,0,255))
    gray=Image.alpha_composite(black_background,rgba).convert('L')
    resized=ImageOps.contain(gray,(128,128),method=Image.Resampling.LANCZOS)
    canvas=Image.new('L',(128,128),0)
    canvas.paste(resized,((128-resized.width)//2,(128-resized.height)//2))
    pixels=canvas.load()
    return bytes(((((pixels[x,y]*15+127)//255)<<4)|((pixels[x+1,y]*15+127)//255))
                 for y in range(128) for x in range(0,128,2))

def build(frame,*,hz=2_000_000,contrast=128,chunk=128,pins=None):
    pins = pins if pins is not None else DisplayPins()
    if pins.controller != 'ssd1327': raise ValueError('Use build_display_splash.py for the configured backend')
    if len(frame)!=8192: raise ValueError('expected 8192 framebuffer bytes')
    if not 100000<=hz<=8000000 or not 0<=contrast<=255 or not 1<=chunk<=4096:
        raise ValueError('invalid splash parameters')
    lines=[f'# SSD1327 SPI0/CE0, DC{pins.dc_pin}, RST{pins.rst_pin} MUST ALREADY BE HIGH',
           f'define oled spi [copi 10] [cipo 9] [sclk 11] [cs 8] [dc {pins.dc_pin}] [freq {hz}]']
    for command in INIT:
        command_bytes=list(command)
        if command_bytes[0]==0x81: command_bytes[1]=contrast
        # SSD1327 command parameters must also be sent with D/C low.
        # SplashAsm changes D/C high after the first byte of a normal
        # transaction, so emit every command byte separately.
        lines.extend(f'oled 0x{byte_value:02x}' for byte_value in command_bytes)
    lines += ['oled 0x15','oled 0x00','oled 0x3f',
              'oled 0x75','oled 0x00','oled 0x7f','oled 0x5c']
    for offset in range(0,len(frame),chunk):
        chunk_bytes = frame[offset:offset+chunk]
        lines.append('oled [DATA_ONLY] '
                     +' '.join(f'0x{byte_value:02x}' for byte_value in chunk_bytes))
    return '\n'.join(lines)+'\n'

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('png',type=Path,nargs='?',default=None,
                        help='custom PNG used as-is (default: localized standard start screen in '
                        'the language chosen in the menu, else from ui.toml)')
    parser.add_argument('-o','--output',type=Path,default=Path('ssd1327.splash'))
    parser.add_argument('--spi-hz',type=int,default=2_000_000)
    parser.add_argument('--contrast',type=int,default=128)
    parser.add_argument('--display-config',type=Path,default=None,
                        help='TOML with optional [display] SPI/DC/RESET pins '
                        '(default: player.toml in the standard config directory)')
    args=parser.parse_args()
    if args.png is None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
        from sonoscdplayer.ui.system_screens import screen_image
        from sonoscdplayer.ui.i18n import available_languages
        from sonoscdplayer.ui.config import load_ui_config
        from sonoscdplayer.ui.language_state import UiState
        # The firmware cannot read the menu language at boot: build it in.
        language = (UiState(log=lambda message: None).language(available_languages())
                    or load_ui_config().language)
        framebuffer=to_frame(screen_image('start', language))
    else:
        with Image.open(args.png) as png_image:
            png_image.load()
            framebuffer=to_frame(png_image)
    if args.display_config is None:
        from sonoscdplayer.system import config_paths
        args.display_config = config_paths.player_config()
    pins = load_display_pins(args.display_config)
    args.output.write_text(build(framebuffer,hz=args.spi_hz,contrast=args.contrast,pins=pins),encoding='utf-8')
    print(f'Wrote {args.output}: {len(framebuffer)} framebuffer bytes')

if __name__=='__main__': main()
