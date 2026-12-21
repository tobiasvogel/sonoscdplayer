"""A track read slower than playback continues with reduced error correction (-Y)."""
import os
import stat
import sys

from sonoscdplayer.audio import track_http_server as server
from sonoscdplayer.audio.track_http_server import (CHUNK, SECTOR, TrackStream,
                                                   with_reduced_correction)

FAKE_CDPARANOIA = '''#!{python}
"""Fake cdparanoia: slow with full correction, fast with -Y; honours a start sector."""
import sys, time
args = sys.argv[1:]
with open({log!r}, "a") as log:
    log.write(" ".join(args) + "\\n")
track = next(a for a in args if a[:1].isdigit())
start = 0
if "[" in track:
    minutes, rest = track.split("[")[1].rstrip("]").split(":")
    seconds, frames = rest.split(".")
    start = ((int(minutes) * 60 + int(seconds)) * 75 + int(frames)) * {sector}
total = {total}
slow = "-Y" not in args
position = start
out = sys.stdout.buffer
while position < total:
    size = min({chunk}, total - position)
    # Every PCM frame carries its own position, so gaps or repeats show.
    out.write(b"".join((((position + i) // 4) % 65536).to_bytes(4, "little")
                       for i in range(0, size, 4)))
    out.flush()
    position += size
    if slow:
        time.sleep({pause})
'''


def expected_pcm(total):
    return b''.join(((i // 4) % 65536).to_bytes(4, 'little') for i in range(0, total, 4))


def fake_drive(tmp_path, monkeypatch, *, total, pause):
    folder = tmp_path / 'bin'
    folder.mkdir()
    log = tmp_path / 'calls.txt'
    program = folder / 'cdparanoia'
    program.write_text(FAKE_CDPARANOIA.format(python=sys.executable, log=str(log), total=total,
                                              chunk=CHUNK, sector=SECTOR, pause=pause))
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv('PATH', f'{folder}{os.pathsep}{os.environ["PATH"]}')
    return log


def read_all(stream, total):
    reader = stream.attach(0)
    stream.start()
    data = b''
    while len(data) < total:
        part = stream.ring.read(reader, CHUNK, timeout=10)
        if not part:
            break
        data += part
    stream.thread.join(10)
    stream.shutdown()
    return data


def test_slow_read_continues_with_reduced_correction(tmp_path, monkeypatch, capsys):
    total = 20 * CHUNK
    # One block per 0.5 s = 0.67x playback speed; a short window for the test.
    monkeypatch.setattr(server, 'SLOW_READ_WINDOW_SECONDS', 1.0)
    log = fake_drive(tmp_path, monkeypatch, total=total, pause=0.5)
    stream = TrackStream(total, total + CHUNK, ['cdparanoia', '-q', '-d', '/dev/sr0', '-r', '7', '-'],
                         write_timeout=5)
    data = read_all(stream, total)
    assert stream.error is None
    assert data == expected_pcm(total)                    # no gap, no repeat
    calls = log.read_text().splitlines()
    assert len(calls) == 2
    assert '-Y' not in calls[0].split() and '-Y' in calls[1].split()
    assert '7[' in calls[1]                                # continued where it was
    assert 'reduced error correction' in capsys.readouterr().out


def test_fast_read_keeps_full_correction(tmp_path, monkeypatch):
    total = 12 * CHUNK
    monkeypatch.setattr(server, 'SLOW_READ_WINDOW_SECONDS', 1.0)
    log = fake_drive(tmp_path, monkeypatch, total=total, pause=0.1)   # about 3x
    stream = TrackStream(total, total + CHUNK, ['cdparanoia', '-q', '-d', '/dev/sr0', '-r', '3', '-'],
                         write_timeout=5)
    assert read_all(stream, total) == expected_pcm(total)
    assert len(log.read_text().splitlines()) == 1


def test_option_is_added_once_and_only_to_cdparanoia():
    command = ['cdparanoia', '-q', '-d', '/dev/sr0', '-r', '3', '-']
    reduced = with_reduced_correction(command)
    assert reduced == ['cdparanoia', '-Y', '-q', '-d', '/dev/sr0', '-r', '3', '-']
    assert with_reduced_correction(reduced) == reduced
    assert with_reduced_correction(['python3', '-c', 'x']) == ['python3', '-c', 'x']
