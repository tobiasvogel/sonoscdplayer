#!/usr/bin/env python3
"""Write offline PNG previews of the display confirmation (no hardware I/O)."""
import argparse
from pathlib import Path
import sys
from random import Random

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from sonoscdplayer.ui.display_confirmation import DisplayConfirmation
from sonoscdplayer.ui.i18n import available_languages
from sonoscdplayer.ui.renderers.oled_128_confirmation import render_confirmation


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--language', choices=available_languages(), default='de')
    args = parser.parse_args(argv)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for color, label in ((True, 'color'), (False, 'gray')):
        session = DisplayConfirmation(color=color, now_ns=0,
                                      deadline_ns=120_000_000_000, rng=Random(42))
        for step in (1, 2):
            view = session.view
            render_confirmation(view, color=color, seconds=120 if step == 1 else 99,
                                language=args.language).save(
                args.output_dir / f'{label}-{step}-initial.png')
            # Only a synthetic session is advanced for preview generation.
            now = step * 100
            session.presented(view.revision, now_ns=now)
            session.sample(pressed=False, now_ns=now + 1)
            index = next(i for i in range(4) if view.challenge.correct(i))
            for turn in range(index + 1):
                tick = now + 2 + turn * 3
                session.sample(pressed=False, turn=1, now_ns=tick)
                session.presented(session.view.revision, now_ns=tick + 1)
                session.sample(pressed=False, now_ns=tick + 2)
            render_confirmation(session.view, color=color, seconds=100 if step == 1 else 80,
                                language=args.language).save(
                args.output_dir / f'{label}-{step}-selected.png')
            session.sample(pressed=True, now_ns=now + 20)
            session.sample(pressed=False, now_ns=now + 21)
        assert session.view.status == 'passed'
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
