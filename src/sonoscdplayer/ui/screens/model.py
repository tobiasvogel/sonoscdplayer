"""Immutable display model, independent of storage, Sonos and GPIO."""
from dataclasses import dataclass
from typing import Literal

ModelScreen = Literal['idle', 'playback', 'menu']

@dataclass(frozen=True)
class DisplayModel:
    """What the OLED shows: screen, disc and track data, playback, speaker menu."""
    screen: ModelScreen = 'idle'
    disc_present: bool = True
    album: str | None = None
    artist: str | None = None
    title: str | None = None
    # The current track's own artist, when it differs from the album artist
    # (compilations); shown during playback instead of the album name.
    track_artist: str | None = None
    track: int = 1
    track_count: int = 0
    cover: str | None = None
    playback: Literal['stopped', 'playing', 'paused'] = 'stopped'
    speaker: str | None = None
    elapsed_seconds: int | None = None
    duration_seconds: int | None = None
    speakers: tuple[str, ...] = ()
    speakers_searching: bool = False
    focus_index: int = 0
    selected_index: int | None = None
    # Optional UID-backed checkbox mode; legacy solo UI remains unchanged.
    checkbox_mode: bool = False
    checked_indices: tuple[int, ...] = ()
    disc_phase: str | None = None
