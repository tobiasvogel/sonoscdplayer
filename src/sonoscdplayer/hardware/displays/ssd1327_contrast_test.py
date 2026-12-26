"""Standalone manual SSD1327 contrast test, no player access.

Use --gpio --execute for hardware; otherwise prints the proposed sequence only.
"""
from __future__ import annotations
import argparse
import json
import time
from sonoscdplayer.hardware.displays.ssd1327 import DisplayConfig, Framebuffer, SSD1327

DEFAULT_LEVELS = (16, 32, 64, 96, 128, 160, 192, 224)

def parse_levels(value):
    """Comma-separated contrast values (0..255) from the command line."""
    try:
        levels = tuple(int(piece.strip()) for piece in value.split(','))
    except ValueError as exc:
        raise ValueError('contrast levels must be comma-separated integers') from exc
    if not levels or len(levels) > 32 or any(not 0 <= contrast_level <= 255
                                             for contrast_level in levels):
        raise ValueError('provide 1..32 contrast levels in range 0..255')
    return levels

def main(argv=None):
    """Command line: show a test image at several contrast levels."""
    parser=argparse.ArgumentParser(description='Manual SSD1327 contrast test')
    parser.add_argument('--gpio',action='store_true')
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--spi-hz',type=int,default=2_000_000)
    parser.add_argument('--levels',default=','.join(map(str,DEFAULT_LEVELS)),
                        help='comma-separated SSD1327 contrast values 0..255')
    parser.add_argument('--seconds',type=float,default=3.0,help='time per contrast level')
    parser.add_argument('--pattern',choices=['gray','text','grid','checker'],default='gray')
    arguments=parser.parse_args(argv)
    if arguments.gpio != arguments.execute:
        parser.error('--gpio and --execute must be given together')
    if not 0 < arguments.seconds <= 60: parser.error('--seconds must be >0 and <=60')
    try: levels=parse_levels(arguments.levels)
    except ValueError as exc: parser.error(str(exc))
    config=DisplayConfig(spi_hz=arguments.spi_hz,contrast=levels[0])
    display=SSD1327(config) if arguments.execute else None
    try:
        if display:
            display.open()
            display.show(Framebuffer().test_image(arguments.pattern))
        for contrast_level in levels:
            if display: display.set_contrast(contrast_level)
            print(json.dumps({'contrast':contrast_level,'pattern':arguments.pattern,'hardware':arguments.execute}),flush=True)
            if display: time.sleep(arguments.seconds)
    finally:
        if display: display.close()

if __name__=='__main__': main()
