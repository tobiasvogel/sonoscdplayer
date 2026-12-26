"""WEB-03b: asynchronous release search and explicit selection for MetadataWorker.

The mixin deliberately has no own executor and no optical drive access. Its
methods are called only on the serialized player worker; all remote/SQLite
work uses the existing MetadataWorker executor.
"""
from __future__ import annotations

from sonoscdplayer.metadata.local_metadata import local_metadata_from_cdtext
from sonoscdplayer.metadata.manual_edits import disc_token_from_identity
from sonoscdplayer.metadata.pending_writes import (WRITES_BEFORE_RELEASE_SELECTION,
                                                   refuse_if_metadata_write_pending)
from sonoscdplayer.metadata.release_selection import (
    confirm_release, release_detail, release_summaries, valid_release_id,
)


class ReleaseWorkflow:
    """Mixin of the metadata worker: search MusicBrainz releases for the inserted
    disc and apply the one the user chose.
    """
    def _init_releases(self):
        self._release_lookup = None
        self._release_selection = None
        self._release_candidates_by_id = {}
        self._release_search_state = {'status': 'idle', 'candidates': [], 'total': 0,
                                      'error': None, 'seq': 0}

    def _reset_releases(self):
        # A superseded future may finish, but its completion is never adopted.
        self._init_releases()

    def _release_identity(self, disc_token):
        if (type(disc_token) is not str or len(disc_token) != 32 or
                any(character not in '0123456789abcdef' for character in disc_token)):
            raise ValueError('invalid disc token')
        if self._last_toc is None or self._result is None:
            raise ValueError('no identified disc ready')
        identity = self._identify(self._last_toc)
        if (disc_token_from_identity(identity) != disc_token
                or self._result.get('edit_token') != disc_token):
            raise ValueError('disc changed; reload metadata')
        return identity

    def enqueue_release_search(self, *, disc_token):
        """Start searching releases for the inserted disc in the background.

        Raises:
            ValueError: the token is not the inserted disc.
            RuntimeError: a search or selection is still pending.
        """
        identity = self._release_identity(disc_token)
        if self._release_selection is not None:
            raise RuntimeError('release selection still pending')
        if self._release_lookup is not None:
            raise RuntimeError('release search still pending')
        # Provider I/O is never performed by the player control thread.
        future = self._executor.submit(self._lookup, identity,
                                       track_count=len(self._last_toc.tracks),
                                       timeout_seconds=self._timeout)
        self._release_lookup = (disc_token, future)
        self._release_candidates_by_id = {}
        self._release_search_state.update(status='searching', candidates=[], total=0,
                                          error=None)
        self._release_search_state['seq'] += 1

    def _can_keep_track_edits(self, candidate):
        protected = self._result.get('manual_fields') or ()
        protected_track_fields = [manual_field_key for manual_field_key in protected
                                  if ':' in manual_field_key]
        if not protected_track_fields:
            return True
        if len(candidate.track_titles) != len(self._last_toc.tracks):
            return False
        automatic = self._result.get('_automatic') or self._result
        originals = {row.get('number'): row.get('title')
                     for row in automatic.get('tracks', ()) if isinstance(row, dict)}
        for manual_field_key in protected_track_fields:
            try:
                number = int(manual_field_key.split(':', 1)[0])
            except (TypeError, ValueError):
                return False
            if not 1 <= number <= len(candidate.track_titles):
                return False
            original_title = originals.get(number)
            candidate_title = candidate.track_titles[number-1]
            if not (isinstance(original_title, str) and isinstance(candidate_title, str) and
                    ' '.join(original_title.casefold().split())
                    == ' '.join(candidate_title.casefold().split())):
                return False
        return True

    def release_detail_for(self, *, disc_token, release_id):
        """Tracklist of one candidate of the last search, and whether manual track
        edits can be kept with it.

        Raises:
            ValueError: invalid ID or not among the candidates.
        """
        self._release_identity(disc_token)
        if not valid_release_id(release_id):
            raise ValueError('invalid release ID')
        candidate = self._release_candidates_by_id.get(release_id)
        if candidate is None:
            raise ValueError('release no longer in candidate list')
        detail = release_detail(candidate)
        detail['can_keep_track_edits'] = self._can_keep_track_edits(candidate)
        return detail

    def enqueue_release_selection(self, *, disc_token, release_id, keep_manual):
        """Apply the chosen release to the inserted disc in the background, keeping or
        discarding manual corrections.

        Raises:
            ValueError: invalid request, or track edits cannot be kept with it.
            RuntimeError: another selection or metadata write is pending.
        """
        identity = self._release_identity(disc_token)
        if type(keep_manual) is not bool:
            raise ValueError('choose whether to keep manual corrections')
        if not valid_release_id(release_id):
            raise ValueError('invalid release ID')
        candidate = self._release_candidates_by_id.get(release_id)
        if candidate is None:
            raise ValueError('release no longer in candidate list')
        refuse_if_metadata_write_pending(self, WRITES_BEFORE_RELEASE_SELECTION)
        # A differing medium cannot safely inherit track edits.
        if keep_manual and not self._can_keep_track_edits(candidate):
            raise ValueError('cannot safely map track edits to this release; discard or cancel')
        toc = self._last_toc
        # Standalone ReleaseWorkflow users have no MetadataWorker generation.
        # MetadataWorker always supplies one, so its reinsertion guard remains.
        disc_generation = getattr(self, '_disc_generation', None)
        local = local_metadata_from_cdtext(toc, self._last_cdtext)
        def work():
            return confirm_release(
                self._cache, identity, local, candidate, keep_manual=keep_manual,
                is_still_current=lambda: (getattr(self, '_disc_generation',
                                                  None) == disc_generation and
                                          self._last_toc == toc))
        future = self._executor.submit(work)
        self._release_selection = (disc_token, future)
        self._release_search_state.update(status='saving', error=None)
        self._release_search_state['seq'] += 1

    def _poll_releases(self, toc):
        changed = False
        if self._release_lookup is not None:
            disc_token, future = self._release_lookup
            if future.done():
                self._release_lookup = None
                if self._result is not None and self._result.get('edit_token') == disc_token:
                    try:
                        answer = future.result()
                        local = local_metadata_from_cdtext(toc, self._last_cdtext)
                        candidates = (answer.releases if answer.status in
                                      ('unique', 'ambiguous') else ())
                        summaries = release_summaries(candidates, local, self._policy)
                        self._release_candidates_by_id = {
                            candidate.release_id: candidate for candidate in candidates
                            if valid_release_id(candidate.release_id)
                        }
                        self._release_search_state.update(
                            status='ready' if summaries else 'not_found',
                            candidates=summaries, total=len(self._release_candidates_by_id),
                            error=None if answer.status not in ('offline', 'unavailable', 'error')
                            else 'metadata.error.musicbrainz_unavailable')
                        if answer.status in ('offline', 'unavailable', 'error'):
                            self._release_search_state['status'] = 'error'
                    except Exception:
                        self._release_candidates_by_id = {}
                        self._release_search_state.update(
                            status='error', candidates=[], total=0,
                            error='metadata.error.release_search_failed')
                    self._release_search_state['seq'] += 1
                    changed = True
        if self._release_selection is not None:
            disc_token, future = self._release_selection
            if future.done():
                self._release_selection = None
                if self._result is not None and self._result.get('edit_token') == disc_token:
                    try:
                        future.result()
                    except Exception:
                        self._release_search_state.update(
                            status='ready', error='metadata.error.release_save_failed')
                    else:
                        self._release_search_state.update(status='ready', error=None)
                        self._result = None
                        self._pending = self._pending_toc = None
                        self._retry_at = None
                        self._submit(toc)  # read the newly confirmed cache off-thread
                    self._release_search_state['seq'] += 1
                    changed = True
        return changed

    def _release_snapshot(self):
        if self._result is None:
            return None
        result = self._result.copy()
        search_state = self._release_search_state
        result.update(release_status=search_state['status'],
                      release_candidates=[dict(candidate_summary)
                                          for candidate_summary in search_state['candidates']],
                      release_total=search_state['total'],
                      release_error=search_state['error'],
                      release_seq=search_state['seq'],
                      release_selected_id=self._result.get('release_id'))
        return result
