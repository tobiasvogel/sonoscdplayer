"""Standalone SSD1327 diagnostic, no player/Sonos access."""
from __future__ import annotations
import argparse
import hashlib
import json
import time
from sonoscdplayer.hardware.displays.ssd1327 import DisplayConfig, Framebuffer, SSD1327, FRAME_BYTES


def main(argv=None):
    """Command line: show SSD1327 test images."""
    parser=argparse.ArgumentParser(description='SSD1327 display self-test')
    parser.add_argument('--gpio',action='store_true',help='Use physical SPI and GPIO')
    parser.add_argument('--execute',action='store_true',help='Required hardware authorization')
    parser.add_argument('--spi-hz',type=int,default=2_000_000)
    parser.add_argument('--contrast',type=int,default=128)
    parser.add_argument('--seconds',type=float,default=3)
    parser.add_argument('--pattern',choices=['all','gray','grid','checker','text','clear'],
                        default='all')
    arguments=parser.parse_args(argv)
    if arguments.execute != arguments.gpio:
        parser.error('--gpio and --execute must be given together')
    if not (0 < arguments.seconds <= 60): parser.error('--seconds must be >0 and <=60')
    config=DisplayConfig(spi_hz=arguments.spi_hz, contrast=arguments.contrast)
    patterns=['gray','grid','checker','text'] if arguments.pattern=='all' else [arguments.pattern]
    driver=SSD1327(config) if arguments.execute else None
    try:
        if driver: driver.open()
        for pattern_name in patterns:
            framebuffer=Framebuffer().test_image(pattern_name)
            print(json.dumps({'pattern':pattern_name,'bytes':FRAME_BYTES,'sha256':hashlib.sha256(framebuffer.data).hexdigest()[:16], 'hardware':arguments.execute}),flush=True)
            if driver:
                driver.show(framebuffer)
                time.sleep(arguments.seconds)
    finally:
        if driver: driver.close()

if __name__=='__main__': main()
