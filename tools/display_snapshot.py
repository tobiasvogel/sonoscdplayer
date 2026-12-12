#!/usr/bin/env python3
"""Save what the display shows right now as a PNG (for debugging).

    sudo python3 tools/display_snapshot.py                 # display-<time>.png
    sudo python3 tools/display_snapshot.py -o menu.png --scale 1

The display cannot be read back over SPI, so the display service saves the
last picture it sent (on SIGUSR1) to /run/sonoscdplayer/display.png; this
tool asks for it, waits for it and copies it, enlarged with sharp pixels.
In standby the panel is dark; the picture is what it would show.
Needs root (signal to the service, its private runtime directory).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

SERVICE = 'sonoscdplayer-oled.service'
SNAPSHOT = Path('/run/sonoscdplayer/display.png')


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(description='Save the current display content as a PNG.')
    parser.add_argument('-o', '--output', type=Path,
                        help='output file (default: display-<date>-<time>.png here)')
    parser.add_argument('--scale', type=int, choices=range(1, 9), default=4, metavar='1..8',
                        help='enlarge with sharp pixels (default 4: 512x512)')
    parser.add_argument('--timeout', type=float, default=3.0, help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def modified(path):
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def main(argv=None, *, run=subprocess.run, snapshot=SNAPSHOT, sleep=time.sleep,
         clock=time.monotonic) -> int:
    args = parse_arguments(argv)
    before = modified(snapshot)
    result = run(['systemctl', 'kill', '--kill-whom=main', '--signal=SIGUSR1', SERVICE],
                 capture_output=True, text=True, check=False)
    if result.returncode != 0:
        print(f'Cannot reach {SERVICE} (running? run with sudo?): '
              f'{(result.stderr or "").strip()}', file=sys.stderr)
        return 1
    deadline = clock() + args.timeout
    while modified(snapshot) in (None, before):
        if clock() >= deadline:
            print(f'No picture from {SERVICE} within {args.timeout:.0f} s '
                  f'(journalctl -u {SERVICE} shows why).', file=sys.stderr)
            return 1
        sleep(0.1)
    sleep(0.05)  # the service replaces the file atomically; let it settle
    from PIL import Image
    with Image.open(snapshot) as image:
        standby = image.text.get('standby') == 'yes' if hasattr(image, 'text') else False
        picture = image.resize((image.width * args.scale, image.height * args.scale),
                               Image.Resampling.NEAREST)
    output = args.output or Path(time.strftime('display-%Y%m%d-%H%M%S.png'))
    picture.save(output)
    owner = os.environ.get('SUDO_UID'), os.environ.get('SUDO_GID')
    if all(owner) and os.geteuid() == 0:
        os.chown(output, int(owner[0]), int(owner[1]))   # yours, not root's
    print(f'{output}' + ('  (standby: the panel is dark right now)' if standby else ''))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
