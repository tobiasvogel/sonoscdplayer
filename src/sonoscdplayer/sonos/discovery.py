"""Search the network for Sonos speakers, for the speaker menu.

The result is a snapshot of names and UIDs; nothing is sent to the speakers.
UIDs stay in memory and are never printed. An entry in the menu refers to
one speaker only within the snapshot it came from.
"""
from __future__ import annotations
from dataclasses import dataclass
from collections import Counter
from sonoscdplayer.ui.i18n import Translator

@dataclass(frozen=True)
class Speaker:
    """A speaker as shown in the menu."""
    uid: str
    name: str

@dataclass(frozen=True)
class DiscoverySnapshot:
    """Speakers found by one search, sorted by name."""
    speakers: tuple[Speaker, ...]
    searching: bool = False
    error: str | None = None

    @property
    def names(self) -> tuple[str, ...]:
        """Disambiguate duplicate names without displaying private identifiers."""
        counts = Counter(speaker.name for speaker in self.speakers)
        seen: dict[str, int] = {}
        values = []
        for speaker in self.speakers:
            seen[speaker.name] = seen.get(speaker.name, 0) + 1
            values.append(speaker.name if counts[speaker.name] == 1
                          else f'{speaker.name} ({seen[speaker.name]})')
        return tuple(values)

    def resolve(self, index: int, *, expected_name: str | None = None) -> Speaker | None:
        """Resolve an intent only in this snapshot; caller must revalidate live."""
        if type(index) is not int or not 0 <= index < len(self.speakers):
            return None
        if expected_name is not None and expected_name != self.names[index]:
            return None
        return self.speakers[index]


def from_devices(devices, *, language='de') -> DiscoverySnapshot:
    """Snapshot SoCo objects immediately; no objects escape to the UI."""
    unnamed=Translator(language).translate('label.unnamed_speaker')
    by_uid = {}
    for device in devices or ():
        try:
            uid = device.uid
            name = device.player_name
        except (AttributeError, OSError, ValueError):
            continue
        if not isinstance(uid, str) or not uid.strip():
            continue
        if not isinstance(name, str) or not name.strip():
            name = unnamed
        by_uid[uid] = Speaker(uid=uid, name=name.strip())
    ordered = sorted(by_uid.values(), key=lambda speaker: (speaker.name.casefold(), speaker.uid))
    return DiscoverySnapshot(tuple(ordered))


def discover_speakers(*, timeout=3.0, discover_function=None, language='de') -> DiscoverySnapshot:
    """Use existing SoCo discovery only; bounded attempt, no writes to speakers."""
    if not 0 < timeout <= 10:
        raise ValueError('timeout must be >0 and <=10 seconds')
    if discover_function is None:
        from soco import discover
        discover_function = discover
    try:
        return from_devices(discover_function(timeout=timeout),language=language)
    except Exception as exc:
        return DiscoverySnapshot((), error=type(exc).__name__)
