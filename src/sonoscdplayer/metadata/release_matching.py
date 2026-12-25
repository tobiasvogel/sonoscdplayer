"""Choose among several MusicBrainz releases by comparing them with CD-TEXT.

Scores indicate text agreement, never a calibrated probability. No I/O.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from difflib import SequenceMatcher
import re
import unicodedata

from sonoscdplayer.metadata.local_metadata import LocalDiscMetadata
from sonoscdplayer.metadata.musicbrainz import LookupResult, ReleaseCandidate
from sonoscdplayer.metadata.language_rules import LanguageRules, normalized_for_comparison


# Only exact, final parenthesized/bracketed descriptors are configurable.
# Do not strip arbitrary words from the middle of titles.
_TRAILING_DESCRIPTOR = re.compile(r'\s*[\[(]\s*([^\]\)]+?)\s*[\])]\s*$')


def _clean_descriptor(value: str) -> str:
    return normalized_for_comparison(value)


def _validate_descriptors(name: str, values: tuple[str, ...]) -> tuple[str, ...]:
    if type(values) is not tuple or len(values) > 100:
        raise ValueError(f'{name} must be a tuple of at most 100 terms')
    normalized = []
    for term in values:
        if (type(term) is not str or not 1 <= len(term) <= 80
                or any(character in term for character in '[]()')):
            raise ValueError(f'{name} terms must be short plain strings')
        cleaned_descriptor = _clean_descriptor(term)
        if not cleaned_descriptor or cleaned_descriptor in normalized:
            raise ValueError(f'{name} has empty or duplicate terms')
        normalized.append(cleaned_descriptor)
    return tuple(normalized)



@dataclass(frozen=True)
class MatchingPolicy:
    """When a release may be chosen automatically (score, margin, titles)."""
    auto_match: bool = True
    confidence_threshold: int = 90
    minimum_margin: int = 15
    minimum_track_titles: int = 3
    # Soft qualifiers may vary without excluding a release.
    soft_suffixes: tuple[str, ...] = ('Sing mit', 'TV Version')
    # A different recording/edition qualifier blocks ambiguous auto-selection.
    protected_suffixes: tuple[str, ...] = ('Live', 'Instrumental', 'Remastered', 'Deluxe')
    language_rules: LanguageRules = LanguageRules()

    def __post_init__(self):
        for name in ('confidence_threshold', 'minimum_margin'):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= 100:
                raise ValueError(f'{name} must be an integer between 0 and 100')
        if type(self.minimum_track_titles) is not int or not 1 <= self.minimum_track_titles <= 99:
            raise ValueError('minimum_track_titles must be an integer between 1 and 99')
        if type(self.auto_match) is not bool:
            raise ValueError('auto_match must be boolean')
        soft = _validate_descriptors('soft_suffixes', self.soft_suffixes)
        protected = _validate_descriptors('protected_suffixes', self.protected_suffixes)
        if not isinstance(self.language_rules, LanguageRules):
            raise ValueError('language_rules must be a validated rule pack')
        if set(soft + self.language_rules.soft_suffixes) & set(
                protected + self.language_rules.protected_suffixes):
            raise ValueError('suffix lists must not overlap')


@dataclass(frozen=True)
class ScoredRelease:
    """A release with its total score and the partial scores."""
    release: ReleaseCandidate
    score: int
    album_score: int
    artist_score: int
    tracks_score: int
    structure_score: int
    compared_tracks: int


@dataclass(frozen=True)
class MatchDecision:
    """The chosen release (if any), the reason and all scored candidates."""
    status: str  # unique | confidence | consensus | majority | manual | disabled | not_found
    selected_release_id: str | None
    score: int | None
    margin: int | None
    candidates: tuple[ScoredRelease, ...]
    reason: str
    # For "majority": the names most editions use (None where there is no
    # majority); used instead of the selected release's own names.
    chosen: ReleaseCandidate | None = None


def _normalize(text: str | None, rules: LanguageRules = LanguageRules()) -> str:
    """Script-safe Unicode keys and optional whole-token community aliases."""
    return rules.normalize(text)


def _similarity(left: str | None, right: str | None,
                rules: LanguageRules = LanguageRules()) -> float:
    normalized_left, normalized_right = _normalize(left, rules), _normalize(right, rules)
    if not normalized_left or not normalized_right:
        return 0.0
    return SequenceMatcher(None, normalized_left, normalized_right, autojunk=False).ratio()


def _split_qualifier(text: str | None, policy: MatchingPolicy) -> tuple[str, str | None, str | None]:
    value = unicodedata.normalize('NFKC', text or '')
    match = _TRAILING_DESCRIPTOR.search(value)
    if match:
        descriptor = _clean_descriptor(match.group(1))
        if descriptor in (_clean_descriptor(x) for x in (
                policy.soft_suffixes + policy.language_rules.soft_suffixes)):
            return value[:match.start()], descriptor, 'soft'
        if descriptor in (_clean_descriptor(x) for x in (
                policy.protected_suffixes + policy.language_rules.protected_suffixes)):
            return value[:match.start()], descriptor, 'protected'
    return value, None, None


def _compare_titles(left: str | None, right: str | None,
                    policy: MatchingPolicy) -> tuple[float, bool]:
    left_base, left_qualifier_term, left_qualifier_kind = _split_qualifier(left, policy)
    right_base, right_qualifier_term, right_qualifier_kind = _split_qualifier(right, policy)
    # A protected descriptor is an identity constraint, not stopword noise.
    incompatible = (left_qualifier_kind == 'protected' or right_qualifier_kind == 'protected') and (
        left_qualifier_kind != right_qualifier_kind or left_qualifier_term != right_qualifier_term)
    if incompatible:
        return min(_similarity(left_base, right_base, policy.language_rules), 0.65), True
    if not left_base or not right_base:
        return 0.0, False
    base = _similarity(left_base, right_base, policy.language_rules)
    if left_qualifier_kind == 'soft' or right_qualifier_kind == 'soft':
        # Treat descriptor differences as weak evidence, not exact equivalence.
        if left_qualifier_term != right_qualifier_term:
            base *= 0.96
    return base, False



def score_release(local: LocalDiscMetadata, release: ReleaseCandidate, policy: MatchingPolicy = MatchingPolicy()) -> ScoredRelease:
    """25 artist + 20 album + 45 tracks + 10 exact medium structure."""
    artist = round(25 * _similarity(local.artist, release.artist,
                                    policy.language_rules))
    album_similarity, _album_conflict = _compare_titles(local.album, release.title, policy)
    album = round(20 * album_similarity)
    local_titles = [(index, track.title) for index, track in enumerate(local.tracks) if track.title]
    matching_structure = len(release.track_titles) == len(local.tracks) and len(local.tracks) > 0
    if matching_structure and local_titles:
        ratio = sum(_compare_titles(title, release.track_titles[index], policy)[0]
                    for index, title in local_titles) / len(local_titles)
        tracks = round(45 * ratio)
    else:
        tracks = 0
    structure = 10 if matching_structure else 0
    return ScoredRelease(release, artist + album + tracks + structure,
                         album, artist, tracks, structure,
                         len(local_titles) if matching_structure else 0)



def _has_protected_conflict(local: LocalDiscMetadata, candidate: ReleaseCandidate,
                            policy: MatchingPolicy) -> bool:
    if _compare_titles(local.album, candidate.title, policy)[1]:
        return True
    if len(local.tracks) != len(candidate.track_titles):
        return False
    return any(_compare_titles(track.title, candidate.track_titles[index], policy)[1]
               for index, track in enumerate(local.tracks)
               if track.title and candidate.track_titles[index])


def decide_release(local: LocalDiscMetadata, lookup: LookupResult,
                   policy: MatchingPolicy = MatchingPolicy()) -> MatchDecision:
    """Auto-select unique DiscID hits or unambiguous, corroborated high scores.

    For ambiguous DiscIDs, require album, artist and sufficient local titles.
    Never treat score alone as proof; enforce threshold and runner-up margin.
    """
    ranked = tuple(sorted((score_release(local, release, policy)
                           for release in lookup.releases),
                          key=lambda scored_release: (-scored_release.score,
                                                      scored_release.release.release_id)))
    if lookup.status not in ('unique', 'ambiguous') or not ranked:
        return MatchDecision('not_found', None, None, None, ranked, 'no release available')
    best = ranked[0]
    margin = best.score - ranked[1].score if len(ranked) > 1 else None
    if not policy.auto_match:
        return MatchDecision('disabled', None, best.score, margin, ranked,
                             'automatic matching disabled')
    if lookup.status == 'unique' and len(ranked) == 1:
        return MatchDecision('unique', best.release.release_id, best.score, None,
                             ranked, 'unique MusicBrainz DiscID release')
    if not local.album or not local.artist:
        reason = 'album title and artist required for ambiguous DiscID'
    elif _has_protected_conflict(local, best.release, policy):
        reason = 'conflicting protected recording or edition descriptor'
    elif best.compared_tracks < policy.minimum_track_titles:
        reason = 'insufficient comparable CD-TEXT track titles'
    elif best.structure_score != 10:
        reason = 'unverified release track structure'
    elif best.score < policy.confidence_threshold:
        reason = 'score below threshold'
    elif margin is None or margin < policy.minimum_margin:
        reason = 'margin below minimum'
    else:
        return MatchDecision('confidence', best.release.release_id, best.score,
                             margin, ranked, 'high-confidence CD-TEXT agreement')
    if (not _has_protected_conflict(local, best.release, policy)
            and releases_agree(ranked, len(local.tracks), policy)):
        # Which edition it is cannot be told, but they all name the album,
        # the artist and every track the same: those names are safe to use.
        return MatchDecision('consensus', best.release.release_id, best.score, margin,
                             ranked, 'all releases agree on album, artist and titles')
    if not _has_protected_conflict(local, best.release, policy):
        majority = majority_release(ranked, len(local.tracks), policy)
        if majority is not None:
            return MatchDecision('majority', majority.release_id, best.score, margin, ranked,
                                 'most editions agree on the names', chosen=majority)
    return MatchDecision('manual', None, best.score, margin, ranked, reason)


def majority_release(ranked, track_count, policy: MatchingPolicy = MatchingPolicy()):
    """Names that more than half of the fitting editions use, field by field.

    Only editions that fit the disc structure count, and at least three of
    them. Each name (album, artist, every track title and track artist) is
    taken only if more than half use it (compared like in matching); the
    spelling used most often wins. A field without a majority stays None.
    Returns a ReleaseCandidate with these names and the id of the first
    edition with the majority album name, or None if not even the album or
    one title has a majority.
    """
    comparison_form = policy.language_rules.normalize
    fitting = [scored_release.release for scored_release in ranked
               if scored_release.structure_score == 10
               and len(scored_release.release.track_titles) == track_count]
    if len(fitting) < 3:
        return None

    def pick(values):
        counts, spellings = {}, {}
        for value in values:
            folded_value = comparison_form(value) if value else ''
            if not folded_value:
                continue
            counts[folded_value] = counts.get(folded_value, 0) + 1
            spellings.setdefault(folded_value, {})
            spellings[folded_value][value] = spellings[folded_value].get(value, 0) + 1
        for folded_value, occurrence_count in counts.items():
            if 2 * occurrence_count > len(fitting):
                return max(spellings[folded_value].items(),
                           key=lambda spelling_and_count: spelling_and_count[1])[0]
        return None

    album = pick(release.title for release in fitting)
    artist = pick(release.artist for release in fitting)
    titles = tuple(pick(release.track_titles[i] for release in fitting) for i in range(track_count))
    artists = tuple(pick((release.track_artists[i]
                          if len(release.track_artists) == track_count else None)
                         for release in fitting) for i in range(track_count))
    if album is None and not any(titles):
        return None
    representative = next((release for release in fitting
                           if album and comparison_form(release.title) == comparison_form(album)),
                          fitting[0])
    return ReleaseCandidate(representative.release_id, album, artist, representative.country,
                            representative.date, titles, artists)


def releases_agree(ranked, track_count, policy: MatchingPolicy = MatchingPolicy()):
    """True if all candidates fit the disc and name album, artist and tracks alike.

    Spelling differences that the comparison key folds (case, punctuation,
    "…" versus "...", hyphen characters) do not count as differences.
    """
    if len(ranked) < 2:
        return False
    comparison_form = policy.language_rules.normalize

    def names(release):
        titles = tuple(comparison_form(track_title) for track_title in release.track_titles)
        return comparison_form(release.title), comparison_form(release.artist), titles

    first = names(ranked[0].release)
    album, artist, titles = first
    if not album or not artist or len(titles) != track_count or not all(titles):
        return False
    return all(scored_release.structure_score == 10 and names(scored_release.release) == first
               for scored_release in ranked)


def merged_metadata(local: LocalDiscMetadata, decision: MatchDecision) -> LocalDiscMetadata:
    """Supplement only missing local fields. Do not alter CD-TEXT or ISRC."""
    if not decision.selected_release_id:
        return local
    chosen = decision.chosen or next((scored_release.release
                                      for scored_release in decision.candidates
                                      if scored_release.release.release_id
                                      == decision.selected_release_id),
                                     None)
    if chosen is None:
        return local
    updated_tracks = local.tracks
    if len(chosen.track_titles) == len(local.tracks):
        artists = (chosen.track_artists if len(chosen.track_artists) == len(local.tracks)
                   else (None,) * len(local.tracks))
        # Per-track artists matter on compilations; CD-TEXT still wins.
        updated_tracks = tuple(replace(track, title=track.title or chosen.track_titles[i],
                                       artist=track.artist or artists[i])
                               for i, track in enumerate(local.tracks))
    return replace(local, album=local.album or chosen.title,
                   artist=local.artist or chosen.artist, tracks=updated_tracks)
