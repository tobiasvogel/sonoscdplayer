# Start buffer

Without a start buffer, PLAY takes about ten seconds or more: the drive wakes
up (about 2 s), then cdparanoia needs several seconds before it delivers the
first audio, because its error correction starts up with every read. The start
buffer reads the beginning of the selected track into RAM while the player is
idle, so Sonos can start at once after PLAY; the drive reads on in the
background from where the buffer ends. With 20 seconds of buffer PLAY starts
within about two seconds (the drive wake still comes first).

## When the drive reads

Only while the player is stopped, a CD is read and the drive is awake:

- after a CD was inserted and read,
- after STOP and at the end of the CD,
- 2.5 seconds after a track was chosen (for the new track).

Reading takes about as long as it takes the drive to start plus a few
seconds. It never wakes a drive that went to sleep; after a key press wakes
the drive, the buffer is filled.

## Playing comes first

Filling runs on its own and never holds up the player. PLAY, STOP, eject,
choosing a track and every other action that needs the drive stop it at once.
A buffer that is not complete, or belongs to another CD or track, is not used:
PLAY then starts exactly as without a start buffer.

## Settings

In `[audio_startup]` of `player.toml` (setup asks; also in
`tools/configure.py`, Audio startup):

```toml
start_buffer = true
start_buffer_seconds = 20
```

20 seconds cover typical drives; `tools/measure_drive_start.py` shows what your
drive needs (see [Checking a CD drive](DRIVE_CHECK.md#measuring-the-start-time)).
A second of audio needs about 0.17 MiB of RAM. The buffer goes into the
stream server's RAM buffer, so it can be at most what fits
`[streaming] max_buffer_mib` (16 MiB: about 90 seconds); for several minutes
raise `max_buffer_mib` too. The player limits the length to what fits and says
so in its log. The audio stays in RAM (`/run/sonoscdplayer`), never on the SD
card.

The journal shows each fill (`[start-buffer] track=N ready: 20 s in 9.8 s`) and
each start (`[play-timing]`).
