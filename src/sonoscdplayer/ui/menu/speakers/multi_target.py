"""Read-only Sonos group topology and local checkbox selection.

Never modifies Sonos groups, transports, or persistent player configuration.
An observed topology is *not* an authorization to play; future writes require
new live ownership and topology checks in the player service.
"""
from __future__ import annotations
from dataclasses import dataclass, replace
from sonoscdplayer.sonos.groups import visible_members
from sonoscdplayer.ui.i18n import Translator

@dataclass(frozen=True)
class SpeakerChoice:
    """One speaker that can be chosen in the menu: UID key, name and its current group."""
    key: str
    label: str
    members: tuple[str, ...]
    member_names: tuple[str, ...]

@dataclass(frozen=True)
class Topology:
    """Speakers found by a search, or the error of the search."""
    targets: tuple[SpeakerChoice, ...]
    error: str | None = None

    def keys(self):
        """UIDs of all listed speakers."""
        return frozenset(speaker_choice.key for speaker_choice in self.targets)


def from_devices(devices, *, language='de'):
    """List individual discovered speakers, as returned by discovery.

    Existing Sonos group membership is read-only metadata. Never collapse
    speakers into a synthetic "+N" entry. Nor does an individual checkbox
    authorize independent transport commands to a grouped member.
    """
    unnamed=Translator(language).translate('label.unnamed_speaker')
    entries = {}
    errors = 0
    for device in devices or ():
        try:
            uid, name = device.uid, device.player_name
            if not isinstance(uid, str) or not uid or not isinstance(name, str):
                raise ValueError('invalid speaker')
            group = device.group
            coordinator = group.coordinator
            members = tuple(visible_members(group))
            coordinator_uid = coordinator.uid
            if not isinstance(coordinator_uid, str) or not coordinator_uid or not members:
                raise ValueError('invalid coordinator')
            group_members = []
            for member in members:
                member_uid, member_name = member.uid, member.player_name
                if not isinstance(member_uid, str) or not member_uid or not isinstance(member_name, str):
                    raise ValueError('invalid group member')
                group_members.append((member_uid, member_name.strip() or unnamed))
            if uid not in {member_uid for member_uid, _ in group_members} or coordinator_uid not in {member_uid for member_uid, _ in group_members}:
                raise ValueError('inconsistent group')
            group_members.sort(key=lambda item: (item[1].casefold(), item[0]))
            label = name.strip() or unnamed
            speaker_choice = SpeakerChoice(
                uid, label, tuple(member_uid for member_uid, _ in group_members),
                tuple(member_name for _, member_name in group_members))
            if uid in entries and entries[uid] != speaker_choice:
                return Topology((), 'TopologyChanged')
            entries[uid] = speaker_choice
        except (AttributeError, ValueError, TypeError, OSError):
            errors += 1
    targets = tuple(sorted(entries.values(),
                           key=lambda speaker_choice: (speaker_choice.label.casefold(),
                                                       speaker_choice.key)))
    return Topology(targets, 'IncompleteTopology' if errors else None)


def discover_targets(*,timeout=3,discover_function=None,language='de'):
    """Search the network and return the speakers as Topology."""
    if not 0 < timeout <= 10:
        raise ValueError('timeout must be > 0 and <= 10')
    if discover_function is None:
        from soco import discover
        discover_function=discover
    try:
        return from_devices(discover_function(timeout=timeout),language=language)
    except Exception as exc:
        return Topology((),type(exc).__name__)

@dataclass(frozen=True)
class MultiSelection:
    """Checkbox draft and last player-acknowledged target remain separate."""
    topology: Topology = Topology(())
    draft: frozenset[str] = frozenset()
    applied: frozenset[str] = frozenset()
    focus: int = 0
    notice: str = ''

    def update(self,topology):
        """Take a new search result; the selection is kept even if a speaker is missing."""
        keys=topology.keys()
        missing=(self.draft|self.applied)-keys
        # Keep the last acknowledged target even when discovery temporarily loses
        # a speaker. Never silently shrink or replace the player's target.
        return replace(self,topology=topology,
                       focus=min(self.focus,len(topology.targets)+1),
                       notice='status.missing_targets' if missing else self.notice)

    def action(self,action):
        """Apply a menu action (move focus, toggle, confirm, back)."""
        if action not in ('next','previous','confirm','back'):
            raise ValueError('unknown action')
        if action=='back':
            return replace(self,draft=self.applied,notice='')
        speaker_count=len(self.topology.targets)
        if action in ('next','previous'):
            step = 1 if action=='next' else -1
            return replace(self,focus=max(0,min(speaker_count+1,self.focus+step)),
                           notice='')
        # Back follows Apply. Also accept the old n+2 focus in callers
        # already holding a pre-navigation state; never expose Language here.
        if self.focus>=speaker_count+1:
            return replace(self,draft=self.applied,notice='menu.back')
        if self.focus==speaker_count:
            if self.topology.error or not self.draft:
                return replace(self,notice='status.invalid_selection')
            return replace(self,notice='status.apply_requested')
        if not self.topology.error and 0<=self.focus<speaker_count:
            speaker_uid=self.topology.targets[self.focus].key
            draft=self.draft ^ {speaker_uid}
            return replace(self,draft=frozenset(draft),notice='')
        return self

    def selections(self):
        """Names of the checked speakers, in menu order."""
        return tuple(speaker_choice.label for speaker_choice in self.topology.targets
                     if speaker_choice.key in self.draft)
