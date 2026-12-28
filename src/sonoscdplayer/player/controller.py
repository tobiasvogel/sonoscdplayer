"""The player's playback logic: track server process, Sonos playback, groups.

``Controller`` holds the PlayerState and carries out PLAY, PAUSE, STOP,
NEXT/PREVIOUS and track selection. It starts the track server process
(``TrackServerProcess``), tells Sonos what to play, forms and releases temporary
groups, and follows what Sonos reports (``refresh``). The player service
(player/service.py) owns one Controller and calls it from its worker.

Safety rules: a Sonos STOP is only sent after the speaker was checked twice
to still play our own stream; leaving the service never stops Sonos on its
own; PCM is never written to disk.
"""
from __future__ import annotations

import queue
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

from requests.exceptions import (
    ConnectionError as RequestsConnectionError,
    Timeout as RequestsTimeout,
)

from sonoscdplayer.audio.pcm_ring_buffer import MAX_BUFFER_MIB, MIN_BUFFER_MIB
from sonoscdplayer.audio.table_of_contents import encode_toc_for_command_line
from sonoscdplayer.audio.track_server_process import (forward_server_output, track_stream_url,
                                                      wait_for_disc_audio_reader_start)
from sonoscdplayer.player.state import Mode
from sonoscdplayer.system.private_details import without_private_details
from sonoscdplayer.system.version import version_and_commit as software_info
from sonoscdplayer.sonos.speaker_checks import (SpeakerGrouped, TransportChanged, UriChanged, find_solo_stopped_speaker,
                                                require_our_stream)
from sonoscdplayer.ui.menu.playback_progress import verified_progress
from sonoscdplayer.sonos import groups
from sonoscdplayer.sonos.network_config import ensure_soco_speaker_info_cache
from sonoscdplayer.sonos.network_timing import measure_network, read_grace_event, timed_network
from sonoscdplayer.metadata.status_summary import status_metadata
from sonoscdplayer.sonos.track_metadata import (DEFAULT_ALBUM_PREFIX, cover_route, didl_item, play_queue_position, playing_from_queue, remove_stale_streams,
                            queue_allowed, queue_item_is_ours, remove_queue_block, track_didl)


class TrackServerProcess:
    """The track HTTP server as child process, started per playback.

    ``base`` is the working directory (src/), ``config`` the player.toml path.
    """
    def __init__(self, base, device, config, port, *, popen=subprocess.Popen, startup_prebuffer=True, startup_timeout=45.0, max_buffer_mib=None):
        self.base, self.device, self.config, self.port = base, device, config, port
        if max_buffer_mib is not None and (
                type(max_buffer_mib) is not int
                or not MIN_BUFFER_MIB <= max_buffer_mib <= MAX_BUFFER_MIB):
            raise ValueError('invalid playback buffer size')
        self.max_buffer_mib = max_buffer_mib
        self.popen = popen
        self.startup_prebuffer = startup_prebuffer
        self.startup_timeout = startup_timeout
        self.server_process = None
        self._is_disc_audio_reader_active = False
        self._disc_audio_reader_state_lock = threading.Lock()

    def is_disc_audio_reader_active(self):
        """True while the server's CD reader is running."""
        with self._disc_audio_reader_state_lock:
            return self._is_disc_audio_reader_active if self.alive() else False

    def _observe_line(self, line):
        with self._disc_audio_reader_state_lock:
            if 'READER started' in line:
                self._is_disc_audio_reader_active = True
            elif 'READER end written=' in line:
                self._is_disc_audio_reader_active = False

    def start(self, track, cover=None, disc=False, *, session_id=None, start_pcm=None,
              verified_toc=None):
        """Start the server for ``track`` and wait until its reader runs.

        With ``disc=True`` it serves all tracks of the CD (DiscServer).
        ``start_pcm`` is a start buffer file of this track; the server takes
        it over, so Sonos can start before the CD reader delivers.
        ``verified_toc`` is the TOC the player checked on the drive right
        before this PLAY; the server then does not read it a second time.
        """
        if self.server_process is not None:
            raise RuntimeError('server already attached')
        events = queue.Queue()
        command = ([sys.executable, '-u', '-m', 'sonoscdplayer.audio.track_http_server',
                    '--device', self.device, '--track', str(track),
                    '--port', str(self.port), '--config', str(self.config)]
                   + (['--max-buffer-mib', str(self.max_buffer_mib)]
                      if self.max_buffer_mib is not None else [])
                   + (['--cover', str(cover)] if cover else [])
                   + (['--disc'] if disc else [])
                   + (['--session-id', session_id] if session_id is not None else [])
                   + (['--start-pcm', str(start_pcm)] if start_pcm is not None else [])
                   + (['--verified-toc', encode_toc_for_command_line(verified_toc)]
                      if verified_toc is not None else []))
        server_process = self.popen(command, cwd=self.base, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.server_process = server_process
        with self._disc_audio_reader_state_lock:
            self._is_disc_audio_reader_active = True  # conservative until reader reports completion
        startup_done = threading.Event()
        threading.Thread(target=forward_server_output,
                         args=(server_process, events, time.monotonic(), self._observe_line,
                               startup_done),
                         daemon=True).start()
        try:
            buffered = wait_for_disc_audio_reader_start(events, server_process, timeout=30)
            if self.startup_prebuffer and not buffered:
                wait_startup_pcm(events, server_process, timeout=self.startup_timeout)
            if server_process.poll() is not None:
                raise RuntimeError('stream server exited at startup')
        except BaseException:
            self.close()
            raise
        finally:
            startup_done.set()          # nobody reads the event queue after the start

    def alive(self):
        """True while the server process runs."""
        return self.server_process is not None and self.server_process.poll() is None

    def close(self):
        """Terminate the server process."""
        server_process, self.server_process = self.server_process, None
        with self._disc_audio_reader_state_lock:
            self._is_disc_audio_reader_active = False
        if server_process is not None and server_process.poll() is None:
            server_process.terminate()
            try:
                server_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server_process.kill()
                server_process.wait()


def wait_startup_pcm(events, server_process, *, timeout):
    """Require real PCM before Sonos play_uri; never mistake process start for data."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if server_process.poll() is not None:
            raise RuntimeError('stream server exited before PCM became ready')
        try:
            _, line = events.get(timeout=min(0.2, max(0.01, end - time.monotonic())))
        except queue.Empty:
            continue
        if line is None or 'READER end written=' in line:
            raise RuntimeError('CD reader ended before startup PCM became ready')
        if 'STARTUP_PCM_READY bytes=' in line:
            return
    raise TimeoutError('No CD PCM before startup timeout; Sonos PLAY not sent')


def routed_source_ip(speaker_ip):
    """Local outbound IPv4 source chosen by kernel for the target speaker."""
    if not speaker_ip:
        raise RuntimeError('target has no IP address')
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((speaker_ip, 1400))  # UDP connect does NOT send a packet
        result = sock.getsockname()[0]
    if not result or result.startswith('127.') or result == '0.0.0.0':
        raise RuntimeError('no LAN source address for target')
    return result



# A track counts as played out when its last verified position was this close
# to its end (progress is polled every 2 s; Sonos stops shortly after the end).
END_TOLERANCE_SECONDS = 6
# A position read this recently still describes where Sonos left the last
# track (it may buffer for up to a minute before it gives up).
LAST_POSITION_MAX_AGE_SECONDS = 120

# A start that never reaches PLAYING is given up after this long, whatever
# Sonos reports (e.g. stuck in TRANSITIONING). The error is then released,
# so PLAY or STOP on the device can clear it.
STARTUP_LIMIT_SECONDS = 30

# A short Sonos read outage must not immediately cut off a healthy local stream.
# Beyond this limit we release local resources, without sending a Sonos STOP.
SONOS_READ_GRACE_SECONDS = 10.0
# After NEXT/PREVIOUS on the device moved within our queue block, Sonos can
# still report the previous track for a moment. Until Sonos reports the new
# track, or for at most this long, the player does not follow it back.
OWN_TRACK_CHANGE_SETTLE_SECONDS = 15.0


class Controller:
    """Playback on Sonos for one CD; see the module docstring.

    Args:
        state: the PlayerState to start with.
        uid: default speaker UID (the service passes the selected one to play()).
        host, port: address under which Sonos reaches the track server.
        server: a TrackServerProcess.
        verify: finds and checks the speaker before PLAY.
        route: optional function returning the LAN address for a speaker.
        find_many: finds group members by UID.
    """
    def __init__(self, state, uid, host, port, server, verify=find_solo_stopped_speaker, route=None, find_many=None):
        self.state, self.uid = state, uid
        self.host, self.port = host, port
        self.server, self.verify = server, verify
        self.route = route  # None retains legacy explicit host behavior
        self.owned_url = None
        self.player = None
        self.last_transport = 'UNKNOWN'
        # Monotonic deadline while a device track change within the queue
        # block settles; see OWN_TRACK_CHANGE_SETTLE_SECONDS.
        self._own_track_change_settles_until = None
        self.seen_playing = False
        self.start_monotonic = None
        self._sonos_read_failure_since = None
        self._display_progress = None  # read-only Sonos timing; never used to control PLAY
        self._display_progress_poll_at = None
        self._display_progress_sampled = None  # monotonic time of the last read
        # (track, verified progress, monotonic time) of the last position read
        # while playing; kept across TRANSITIONING (buffering) for the end check.
        self._last_playing_position = None
        self.display_toc = None  # validated startup/idle TOC; never read disc for display
        # Start buffer (player.start_buffer): callable(track) -> file to hand
        # to the stream server, or None. Never blocks; None starts as before.
        self.start_buffer_for = None
        # Set by the service right after it checked the TOC on the drive for a
        # new PLAY; play() hands it to the stream server once and clears it.
        self.toc_checked_for_next_play = None
        self.metadata_snapshot = None  # asynchronously loaded, TOC-qualified display info
        self.album_prefix = DEFAULT_ALBUM_PREFIX  # [sonos] album_prefix, before the album name
        self.use_queue = True        # [sonos] use_queue: play from the queue to show artist/album
        # Our disc block in the Sonos queue: {'first': 1-based position,
        # 'tracks': [track numbers], 'urls': [url per track]} or None.
        self._queue_block = None
        self.auto_advance = True     # [playback] continue: next track after a track ends
        self._pending_advance = None
        self.stopped_since = None
        self.status_hook = None  # optional read-only snapshot publisher
        self.disc_status = None  # optional independent disc observation (DiscMonitor)
        self.find_many = find_many or groups.find_speakers
        self._joined = {}
        self._group_coord = None
        self._group_members = frozenset()
        self._group_uncertain = False
        self._recovery_url = None
        self.group_store = None      # optional PlaybackGroupStore (survives restarts)
        self.last_rejection = None   # {'seq', 'command', 'reason'} of a refused PLAY
        # (track, PLAY entered, PCM ready, Sonos told) of the running start; see _log_play_timing
        self._play_timing = None
        self.selection_hook = None   # selection_hook(uid, members) when the app changes the group
        self.playback_target_revision = 0          # counts selection changes, for the display

    def note_rejection(self, command, reason):
        """Remember a refused PLAY for the display (status ``last_rejection``)."""
        seq = (self.last_rejection or {}).get('seq', 0) + 1
        text = without_private_details(str(reason))[:160]
        self.last_rejection = {'seq': seq, 'command': command, 'reason': text}

    def _store_group(self):
        """Write the current playback group to the group store, if any."""
        if self.group_store is None:
            return
        uids = (({self._group_coord.uid} | set(self._joined))
                if self._joined and self._group_coord is not None else set())
        try:
            self.group_store.save(uids)
        except Exception as exc:
            print(f'[player] playback group not stored: {type(exc).__name__}', flush=True)

    def remembered_group(self):
        """Speakers of the current or last unreleased playback group."""
        current = ({self._group_coord.uid} | set(self._joined)) if self._group_coord else set()
        stored = self.group_store.load() if self.group_store is not None else frozenset()
        return frozenset(current) | stored

    def _url(self, track):
        return track_stream_url(self.host, self.port, track)

    def status(self):
        """One-line summary for the log and the status reply."""
        return (f'mode={self.state.mode.value} track={self.state.selected_track}/'
                f'{len(self.state.track_numbers)} sonos={self.last_transport} '
                f'owned={bool(self.owned_url)} server={self.server.alive()}')
    
    def status_snapshot(self):
        """Read cached state only: no CD, network, or Sonos status queries.

        ``owned`` reports a cached session association, not authorization for
        later destructive commands. Those must repeat live ownership checks.
        """
        active = self.server.alive()
        owned = bool(self.owned_url)
        snapshot = {
            'schema_version': 1,
            'player': {
                'mode': self.state.mode.value,
                'track': self.state.selected_track,
                'track_count': len(self.state.track_numbers),
                'error': self.state.error,
            },
            'sonos': {
                'target_uid': self.uid if owned else None,
                'transport': self.last_transport,
                'owned': owned,
                'group_cleanup_pending': bool(self._group_uncertain),
            },
            'stream': {
                'active': active,
            },
            # Which code runs on the device; read once per process.
            'software': software_info(),
        }
        if (self._display_progress is not None and owned and active
                and self.state.mode in (Mode.PLAYING, Mode.PAUSED)):
            snapshot['progress'] = dict(self._display_progress)
            if self._display_progress_sampled is not None:
                snapshot['progress']['sampled_monotonic'] = round(self._display_progress_sampled, 3)
        if self.disc_status is not None:
            snapshot['disc'] = self.disc_status.snapshot()
        snapshot['target_rev'] = self.playback_target_revision
        if self.last_rejection is not None:
            snapshot['last_rejection'] = dict(self.last_rejection)
        if self.metadata_snapshot is not None:
            # Compact on purpose: status readers have small reply limits.
            snapshot['metadata'] = status_metadata(self.metadata_snapshot,
                                                   self.state.selected_track)
        return snapshot

    @timed_network('ownership')
    def confirm_sonos_ownership(self, player, expected):
        """Check that ``player`` still plays our stream in state ``expected``.

        Also used by sonos.volume before it changes the volume.
        """
        self._follow_sonos(player, expected=expected)

    def _release_group(self, *, owned_url=None, require_stopped=False):
        if not self._joined:
            # Nothing (left) to release: also clear a pending cleanup, e.g.
            # when the remaining members left the group on their own.
            if self._group_uncertain or self._group_coord is not None:
                self._group_uncertain = False
                self._group_coord = None
                self._group_members = frozenset()
                self._recovery_url = None
                self._store_group()
            return True
        options = {'require_stopped': True} if require_stopped else {}
        result = groups.release(self._group_coord, self._joined, owned_url=owned_url, **options)
        _log_release(result)
        remaining = groups.unresolved_members(self._joined, result)
        self._joined = remaining
        self._group_uncertain = bool(remaining)
        if remaining and owned_url is not None:
            self._recovery_url = owned_url
        if not remaining:
            self._group_coord = None
            self._group_members = frozenset()
            self._recovery_url = None
        self._store_group()
        return not remaining

    def resolve_idle_group(self):
        """Release a pending group of our own members if it plays nothing.

        After STOP the release can fail (for example when the coordinator's
        URI no longer proves our stream). The members are still the ones the
        player joined, and if the coordinator is idle nothing is
        interrupted, so they are released without the stream proof. A group
        with other speakers, or one that is playing, stays pending.

        Returns:
            True if no group is pending afterwards.
        """
        if not self._joined:
            return True
        if self.state.mode not in (Mode.STOPPED, Mode.ERROR) or self.owned_url:
            return False
        coordinator = self._group_coord
        try:
            groups.refresh_topology(coordinator)
            if not groups.is_expected_group(coordinator, coordinator.uid, self._joined):
                observed = groups.inspect_recovery(coordinator, self._joined)
                for uid in observed['standalone']:
                    self._joined.pop(uid, None)      # already left on their own
                if not self._joined:
                    self._release_group()
                    return True
                if not groups.is_expected_group(coordinator, coordinator.uid, self._joined):
                    print('[sonos] pending group not released: unexpected topology', flush=True)
                    return False
            transport = coordinator.get_current_transport_info()['current_transport_state']
        except Exception as exc:
            print(f'[sonos] pending group not checked: {type(exc).__name__}', flush=True)
            return False
        if transport not in groups.IDLE_TRANSPORTS:
            print(f'[sonos] pending group not released: coordinator is {transport}', flush=True)
            return False
        return self._release_group()

    def _recover_pending_group_for_play(self):
        """Explicit new PLAY only: release an exact, stopped residual group.

        This path never stops transport or adopts a foreign stream. Unlike
        normal idle-group handling, a paused coordinator is not eligible.
        """
        if (self.state.mode not in (Mode.STOPPED, Mode.ERROR)
                or self.owned_url or self.player is not None
                or self.server.alive() or self.server.is_disc_audio_reader_active()
                or not self._joined):
            return False
        observed = groups.inspect_recovery(self._group_coord, self._joined)
        if observed['state'] == 'blocked':
            return False
        for uid in observed['standalone']:
            self._joined.pop(uid, None)
        if not self._joined:
            return self._release_group()
        # Persist verified departures even if the residual group cannot be
        # released. Do not forget attached or unverifiable members.
        self._store_group()
        return self._release_group(require_stopped=True)

    def _verify_releasing_leftover(self, uid, members):
        """verify(uid); a grouped coordinator is made alone first.

        A leftover group of our own speakers is split; otherwise the chosen
        speaker alone leaves an idle group (see groups.make_alone()). Then
        the check is repeated.
        """
        try:
            return self.verify(uid)
        except SpeakerGrouped as exc:
            if not groups.make_alone(exc.speaker, self.remembered_group()):
                raise
            self.forget_leftover_group()
        return self.verify(uid)

    def forget_leftover_group(self):
        """A leftover group was split: forget it unless a group is still ours."""
        if not self._joined:
            self._store_group()

    def inspect_group_recovery(self):
        """Read-only status; no Sonos mutations or hidden retry."""
        if not self._joined:
            return {'state': 'clear', 'remaining': 0, 'can_resolve': False}
        result = groups.inspect_recovery(self._group_coord, self._joined)
        return {'state': result['state'], 'remaining': len(self._joined),
                'standalone': len(result['standalone']),
                'attached': len(result['attached']),
                'blocked': len(result['blocked']),
                'can_resolve': (result['state'] == 'attached'
                                and bool(self._recovery_url)
                                and self.state.mode in (Mode.NO_DISC, Mode.STOPPED, Mode.ERROR)
                                and not self.owned_url)}

    def resolve_group_recovery(self):
        """Explicit recovery only; never adopt an unknown or foreign session."""
        if self.state.mode not in (Mode.NO_DISC, Mode.STOPPED, Mode.ERROR) or self.owned_url:
            raise RuntimeError('recovery requires inactive player')
        if (self.state.mode == Mode.NO_DISC and
                (self.player is not None or self.server.alive()
                 or self.server.is_disc_audio_reader_active())):
            raise RuntimeError('recovery requires inactive player')
        if not self._joined:
            return self.inspect_group_recovery()
        observed = groups.inspect_recovery(self._group_coord, self._joined)
        if observed['state'] == 'blocked':
            raise RuntimeError('recovery blocked by unknown topology')
        for uid in observed['standalone']:
            self._joined.pop(uid)
        if observed['state'] == 'clear':
            self._joined.clear()
            self._group_uncertain = False
            self._group_coord = None
            self._group_members = frozenset()
            self._recovery_url = None
            self._store_group()
            return self.inspect_group_recovery()
        if not self._recovery_url:
            raise RuntimeError('recovery has no verified owned stream')
        # Recheck the coordinator URI before issuing any group mutation.
        if self._group_coord.get_current_track_info().get('uri') != self._recovery_url:
            raise RuntimeError('recovery stream ownership changed')
        result = groups.release(self._group_coord, self._joined,
                                     owned_url=self._recovery_url)
        self._joined = groups.unresolved_members(self._joined, result)
        self._group_uncertain = bool(self._joined)
        if not self._joined:
            self._group_coord = None
            self._group_members = frozenset()
            self._recovery_url = None
        self._store_group()
        return self.inspect_group_recovery()

    def _verify_retained_group(self, uid):
        coordinator = self._group_coord
        if coordinator is None or coordinator.uid != uid:
            raise RuntimeError('retained coordinator mismatch')
        groups.refresh_topology(coordinator)
        if not groups.is_expected_group(coordinator, uid, self._group_members):
            raise RuntimeError('retained group topology changed')
        if coordinator.get_current_transport_info()['current_transport_state'] != 'STOPPED':
            raise RuntimeError('retained coordinator is not STOPPED')
        return coordinator

    def refresh(self):
        """Follow Sonos: confirm playback, notice pause/stop/track changes and errors.

        Called regularly by the service's worker while something plays.
        """
        if self.state.mode not in (Mode.STARTING, Mode.PLAYING, Mode.PAUSED):
            return
        if not self.server.alive():
            self._fail('stream server exited while playing')
            return
        try:
            player = self._follow_group(self.verify_existing())
            transport = player.get_current_transport_info()['current_transport_state']
            self.last_transport = transport
            if (self.state.mode == Mode.STARTING and not self.seen_playing
                    and transport != 'PLAYING' and self.start_monotonic is not None
                    and time.monotonic() - self.start_monotonic >= STARTUP_LIMIT_SECONDS):
                self._fail(f'Sonos did not start playing within {STARTUP_LIMIT_SECONDS} s '
                           f'(transport {transport}); startup aborted')
                return
            if transport == 'TRANSITIONING':
                self._follow_sonos(player)
            if transport == 'PLAYING':
                self.stopped_since = None
                self.confirm_sonos_ownership(player, 'PLAYING')
                self.seen_playing = True
                if self.state.mode == Mode.STARTING:
                    self.state = self.state.playback_confirmed()
                    self._log_play_timing()
                elif self.state.mode == Mode.PAUSED:
                    self.state = self.state.resumed()
                    print('[player] PLAYING confirmed', flush=True)
            elif transport == 'PAUSED_PLAYBACK' and self.state.mode in (Mode.PLAYING, Mode.PAUSED):
                self.confirm_sonos_ownership(player, 'PAUSED_PLAYBACK')
                if self.state.mode == Mode.PLAYING:
                    self.state = self.state.paused()
            elif transport == 'STOPPED' and self.state.mode == Mode.STARTING and not self.seen_playing:
                # Sonos can abort a slow first GET without ever reaching PLAYING.
                # Require a grace period so a transient STOPPED does not abort startup.
                now = time.monotonic()
                if self.stopped_since is None:
                    self.stopped_since = now
                if (self.start_monotonic is not None and now - self.start_monotonic >= 20
                        and now - self.stopped_since >= 5):
                    self._fail('Sonos remained STOPPED without confirmed PLAYING; startup aborted')
            elif transport == 'STOPPED' and self.seen_playing:
                # Do not call this a natural end if the URI has changed.
                current_track_info = player.get_current_track_info()
                group_proof_url = self.owned_url
                wrapped = False
                if current_track_info.get('uri') != self.owned_url:
                    # At the end of the queue Sonos jumps back to its first
                    # entry - possibly the first track of our own block.
                    # Still a natural end if our block is untouched in the
                    # queue that is playing; otherwise fail closed.
                    if not self._block_intact(player):
                        self._fail('Sonos URI changed before STOPPED')
                        return
                    group_proof_url = None   # proven through our queue block
                    # Sonos jumps back after the end of its queue, but also when
                    # it gives up on the last track (e.g. the CD reads too
                    # slowly); a recent position far before its end tells.
                    wrapped = not self._gave_up_on_last_track()
                    first = self._block_track(current_track_info.get('uri'))
                    if first is not None and wrapped:
                        self.state = self.state.followed(first)
                # In block mode Sonos plays on by itself.
                advance = (None if self._queue_block
                           else self._next_after_end(self._display_progress))
                has_disc_played_out = advance is None and self._has_disc_played_out(wrapped)
                self.state = self.state.natural_end()
                if has_disc_played_out and self.state.selected_track != self.state.track_numbers[0]:
                    # Like a CD player: after the last track the disc starts
                    # from the beginning again on the next PLAY.
                    self.state = self.state.select(self.state.track_numbers[0])
                    print('[player] disc played to its end; back to the first track', flush=True)
                self.owned_url = None
                self.player = None
                self.server.close()
                if advance is None:
                    # Release the group while our stream still proves it is
                    # ours; emptying the queue first would change the URI.
                    self._release_group(owned_url=group_proof_url)
                else:
                    # Like a CD player: the next track follows. The group stays.
                    self._pending_advance = advance
                self._drop_queue_entry(player)
                print('[player] STOPPED observed; local server closed', flush=True)
            elif transport == 'TRANSITIONING':
                self.stopped_since = None
            elif transport not in ('STOPPED', 'TRANSITIONING', 'PLAYING'):
                self._fail(f'unexpected Sonos transport state: {transport}')
            # Timing is advisory display data, not an ownership or control
            # condition. Isolate Sonos time-query errors from playback health.
            if (self.state.mode in (Mode.PLAYING, Mode.PAUSED)
                    and transport in ('PLAYING', 'PAUSED_PLAYBACK')
                    and self.owned_url):
                now = time.monotonic()
                if (self._display_progress_poll_at is None
                        or now - self._display_progress_poll_at >= 2.0):
                    self._display_progress_poll_at = now
                    self._display_progress = None
                    try:
                        duration = None
                        if self.display_toc is not None and self.state.selected_track is not None:
                            track = self.display_toc.get_track(self.state.selected_track)
                            duration = int(track.duration_seconds + 0.5)
                        current_track_info = player.get_current_track_info()
                        # When the speaker answered, roughly: the display
                        # counts on from here (never more than a few seconds).
                        self._display_progress_sampled = (now + time.monotonic()) / 2
                        self._display_progress = verified_progress(
                            current_track_info, self.owned_url, duration_fallback=duration)
                        if self._display_progress is not None:
                            self._last_playing_position = (
                                self.state.selected_track, dict(self._display_progress),
                                self._display_progress_sampled)
                    except Exception:
                        pass
            else:
                self._display_progress = None
                self._display_progress_poll_at = None
            # A successful complete observation restores trust in the live state.
            if self._sonos_read_failure_since is not None:
                read_grace_event('read_grace_recovered', self._sonos_read_failure_since)
                print('[player] Sonos status reachable again; ownership rechecked', flush=True)
                self._sonos_read_failure_since = None
        except UriChanged as exc:
            if self._is_our_uri(exc.uri):
                # Sonos went on to the next track of our disc between two
                # reads (it happens right at a track change). The next
                # refresh follows it; nothing foreign is adopted.
                print('[player] Sonos moved to another track of the disc during the check; '
                      'rechecking', flush=True)
            else:
                self._fail(f'ownership/status check failed: RuntimeError: {exc}')
        except TransportChanged as exc:
            # Play/pause in the Sonos app between our two reads: the next
            # refresh sees the new state. UID, group and URI are still checked
            # on every refresh, so nothing foreign is adopted here.
            print(f'[player] transport changed during check ({exc}); rechecking', flush=True)
        except (TimeoutError, ConnectionError,
                RequestsTimeout, RequestsConnectionError) as exc:
            now = time.monotonic()
            if (self.state.mode == Mode.STARTING and not self.seen_playing
                    and self.start_monotonic is not None
                    and now - self.start_monotonic >= STARTUP_LIMIT_SECONDS):
                self._fail(f'Sonos did not start playing within {STARTUP_LIMIT_SECONDS} s '
                           '(status unavailable); startup aborted', skip_queue_cleanup=True)
                return
            if self._sonos_read_failure_since is None:
                self._sonos_read_failure_since = now
                read_grace_event('read_grace_started', now, now=now)
                print(f'[player] Sonos status temporarily unavailable: {type(exc).__name__}; '
                      'keeping local stream, no Sonos command sent', flush=True)
            if now - self._sonos_read_failure_since < SONOS_READ_GRACE_SECONDS:
                return
            read_grace_event('read_grace_expired', self._sonos_read_failure_since, now=now)
            self._fail(f'Sonos status unavailable for {SONOS_READ_GRACE_SECONDS:g} s; '
                       'local stream closed; no Sonos STOP sent', skip_queue_cleanup=True)
            return
        except Exception as exc:
            self._fail(f'ownership/status check failed: {type(exc).__name__}: {exc}')
        if self._pending_advance is not None:
            track, self._pending_advance = self._pending_advance, None
            self._advance_to(track)

    def _is_our_uri(self, uri):
        """True for the stream URL we started or one of our disc block."""
        if not uri:
            return False
        block = self._queue_block
        return uri == self.owned_url or bool(block and uri in block['urls'])

    @timed_network('follow_group')
    def _follow_group(self, player):
        """Go along with group changes made in the Sonos app.

        Speakers added to or removed from our group become part of the
        playback (and are released at its end like the ones we joined).
        If the playback was moved to another coordinator, which happens
        when the app takes our coordinator out of the group, we follow the
        speaker that now plays our stream. Anything else is left to the
        ownership checks. Returns the coordinator to use.
        """
        if player.uid != self.uid:
            return player                      # another device: the checks refuse it
        group = player.group
        members = {member_speaker.uid: member_speaker
                   for member_speaker in groups.visible_members(group)
                   if member_speaker.uid != self.uid}
        if group.coordinator.uid == self.uid and set(members) == set(self._joined):
            return player                      # nothing changed (no extra Sonos calls)
        # Only our coordinator or a speaker of our group may take over.
        candidates = {}
        read_failure = None
        if group.coordinator.uid == self.uid:
            candidates[self.uid] = player
        for member in self._joined.values():
            try:
                coordinator = member.group.coordinator
            except (TimeoutError, ConnectionError,
                    RequestsTimeout, RequestsConnectionError) as exc:
                read_failure = exc
                continue
            except Exception:
                continue
            if coordinator.uid in self._joined:
                candidates.setdefault(coordinator.uid, coordinator)
        # Prefer our own coordinator, then anyone else playing our stream.
        ordered = sorted(candidates.values(), key=lambda c: c.uid != self.uid)
        for coordinator in ordered:
            try:
                transport = coordinator.get_current_transport_info()['current_transport_state']
                uri = coordinator.get_current_track_info().get('uri')
            except (TimeoutError, ConnectionError,
                    RequestsTimeout, RequestsConnectionError) as exc:
                read_failure = exc
                continue
            except Exception:
                continue
            if transport in ('PLAYING', 'PAUSED_PLAYBACK', 'TRANSITIONING') and self._is_our_uri(uri):
                self._adopt_group(coordinator)
                return coordinator
        # No candidate proved ownership; do not infer an end or adopt a
        # different topology from incomplete observations.
        if read_failure is not None:
            raise read_failure
        if group.coordinator.uid == self.uid:
            # Our coordinator, but not playing (yet): only take over membership.
            self._adopt_group(player)
        return player

    def _adopt_group(self, coordinator):
        group = coordinator.group
        members = {member_speaker.uid: member_speaker
                   for member_speaker in groups.visible_members(group)
                   if member_speaker.uid != coordinator.uid}
        changed = coordinator.uid != self.uid or set(members) != set(self._joined)
        if coordinator.uid != self.uid:
            print(f'[player] playback moved to another speaker in the Sonos app; '
                  f'following ({len(members)} member(s))', flush=True)
            self.uid = coordinator.uid
            self.player = coordinator
        elif set(members) != set(self._joined):
            print(f'[player] group changed in the Sonos app; now {len(members)} member(s)',
                  flush=True)
        self._joined = members
        self._group_coord = coordinator if members else None
        self._group_members = frozenset(members)
        self._store_group()
        if changed and self.selection_hook is not None:
            # The selection follows changes made in the Sonos app.
            try:
                self.selection_hook(coordinator.uid, tuple(sorted(members)))
            except Exception as exc:
                print(f'[player] selection not updated: {type(exc).__name__}', flush=True)

    def _toc_duration(self, track):
        try:
            return int(self.display_toc.get_track(track).duration_seconds + 0.5)
        except Exception:
            return None

    def _next_after_end(self, progress):
        """Next track number after a real end of track, else None.

        Sonos reports STOPPED the same way for its own STOP button; only a
        last verified position within END_TOLERANCE of the end counts as the
        track having played out. The last track ends the disc as before.
        """
        if not self.auto_advance or not isinstance(progress, dict):
            return None
        elapsed, duration = progress.get('elapsed_seconds'), progress.get('duration_seconds')
        if type(elapsed) is not int or type(duration) is not int or \
                duration - elapsed > END_TOLERANCE_SECONDS:
            return None
        numbers = self.state.track_numbers
        index = numbers.index(self.state.selected_track)
        return numbers[index + 1] if index + 1 < len(numbers) else None

    def _gave_up_on_last_track(self, *, now=None):
        """True if Sonos left the last track far before its end (not a played-out disc).

        Uses the last position read while playing, if it is recent (Sonos
        may have been buffering, TRANSITIONING, before it gave up).
        """
        numbers = self.state.track_numbers
        if not numbers or self._last_playing_position is None:
            return False
        track, progress, sampled = self._last_playing_position
        now = time.monotonic() if now is None else now
        elapsed, duration = progress.get('elapsed_seconds'), progress.get('duration_seconds')
        if (track != numbers[-1] or sampled is None
                or now - sampled > LAST_POSITION_MAX_AGE_SECONDS
                or type(elapsed) is not int or type(duration) is not int):
            return False
        if duration - elapsed <= END_TOLERANCE_SECONDS:
            return False
        print(f'[player] Sonos left the last track at {elapsed}/{duration} s; '
              'not counted as the end of the disc', flush=True)
        return True

    def _has_disc_played_out(self, wrapped):
        """True if a STOPPED means the last track of the disc has played out.

        ``wrapped``: Sonos jumped back to the start of its queue, which it only
        does at the end of the queue. Otherwise the last track must be
        selected and its last verified position within END_TOLERANCE of the
        end; a STOP in the Sonos app earlier in the disc keeps the track.
        """
        numbers = self.state.track_numbers
        if not numbers:
            return False
        if wrapped:
            return True
        if self.state.selected_track != numbers[-1]:
            return False
        progress = self._display_progress
        if not isinstance(progress, dict):
            return False
        elapsed, duration = progress.get('elapsed_seconds'), progress.get('duration_seconds')
        return (type(elapsed) is int and type(duration) is int
                and duration - elapsed <= END_TOLERANCE_SECONDS)

    def _advance_to(self, track):
        members = self._group_members
        try:
            self.state = self.state.select(track)
            print(f'[player] track ended; continuing with track {track}', flush=True)
            self.play(members=members)
        except BaseException as exc:
            # play() already set ERROR; keep a joined group for inspection.
            if self._joined:
                self._group_uncertain = True
                self._recovery_url = None
            print(f'[player] continuing failed: {type(exc).__name__}: {exc}', flush=True)

    def _enqueue_disc(self, player, host, meta, cover_url, *, session_id):
        """Append every track as one block at the END of the queue, play the
        selected one. The user's own queue entries are never touched."""
        ensure_soco_speaker_info_cache(player)
        stale = remove_stale_streams(player, f'http://{host}:{self.port}', session_id)
        if stale:
            print(f'[player] removed {stale} queue entries of an earlier session', flush=True)
        tracks = list(self.state.track_numbers)
        urls = [track_stream_url(host, self.port, track_number, session_id=session_id)
                for track_number in tracks]
        first = None
        for index, (number, url) in enumerate(zip(tracks, urls)):
            didl = track_didl(url, meta or {}, number, album_prefix=self.album_prefix,
                              cover_url=cover_url, duration_seconds=self._toc_duration(number))
            position = player.add_to_queue(didl_item(didl))
            if first is None:
                first = position
                self._queue_block = {'first': first, 'tracks': tracks, 'urls': []}
            elif position != first + index:
                raise RuntimeError('queue changed while adding the disc')
            self._queue_block['urls'].append(url)
        # Another controller may have replaced the selected entry while
        # later tracks were added. Check it as we do for NEXT and PREVIOUS.
        selected = tracks.index(self.state.selected_track)
        position = first + selected
        if not queue_item_is_ours(player, position, urls[selected], propagate_read_errors=True):
            raise RuntimeError('queue destination changed; refusing playback')
        measure_network('queue_play', lambda: play_queue_position(player, position))

    def _block_track(self, uri):
        """Track number of ``uri`` if it is one of our block's URLs, else None."""
        block = self._queue_block
        if not block or uri not in block['urls']:
            return None
        return block['tracks'][block['urls'].index(uri)]

    def _follow_sonos(self, player, *, expected=None):
        """Follow our queue track, verifying ownership first when requested.

        Only URLs of our own disc block can become the expected URI. Keep the
        previous track state if a required ownership check fails. Observations
        during TRANSITIONING retain their existing advisory behaviour.
        """
        uri = self.owned_url
        track = None
        if self._queue_block:
            candidate = player.get_current_track_info().get('uri')
            track = self._block_track(candidate)
            if track is not None:
                uri = candidate
        if expected is not None:
            require_our_stream(player, self.uid, uri, expected,
                               frozenset(self._joined))
        if uri == self.owned_url:
            self._own_track_change_settles_until = None     # Sonos is where we are
            return
        if track is None or self._is_own_track_change_settling():
            return
        self.owned_url = uri
        self.state = self.state.followed(track)
        self._display_progress = None
        self._display_progress_poll_at = None
        print(f'[player] Sonos is on track {track}; following', flush=True)

    def _is_own_track_change_settling(self):
        """True while a device NEXT/PREVIOUS within the block has not reached Sonos."""
        deadline = self._own_track_change_settles_until
        if deadline is None:
            return False
        if time.monotonic() < deadline:
            return True
        self._own_track_change_settles_until = None
        return False

    def _block_intact(self, player):
        block = self._queue_block
        if not block:
            return False
        last = len(block['urls']) - 1
        return (playing_from_queue(player, propagate_read_errors=True)
                and queue_item_is_ours(player, block['first'] + last, block['urls'][last],
                                       propagate_read_errors=True))

    def _drop_queue_entry(self, player):
        """Attempt cleanup once; report confirmed removals and discard the block."""
        block, self._queue_block = self._queue_block, None
        if block is None:
            return
        total = len(block['urls'])
        if player is None:
            print(f'[player] queue cleanup incomplete: 0/{total} removals confirmed; '
                  'no target attached; entries may need manual removal', flush=True)
            return
        try:
            removed = remove_queue_block(player, block)
        except Exception as cleanup:
            print(f'[player] queue cleanup incomplete: removal count unknown '
                  f'({type(cleanup).__name__}); entries may need manual removal', flush=True)
            return
        if removed == total:
            print(f'[player] queue cleanup: {removed}/{total} removals confirmed', flush=True)
        else:
            print(f'[player] queue cleanup incomplete: {removed}/{total} removals confirmed; '
                  'remaining entries may need manual removal', flush=True)

    def verify_existing(self):
        """The speaker we play on; raises RuntimeError if there is none."""
        if self.player is None:
            raise RuntimeError('no Sonos target attached')
        return self.player

    def _fail(self, message, *, skip_queue_cleanup=False):
        self.state = self.state.failed(message)
        print(f'[player] ERROR: {message}; no Sonos STOP sent', flush=True)
        url = self.owned_url
        player = self.player
        self.owned_url = None
        self.player = None
        self.server.close()
        # An error here may mean the topology, URI or transport could not be
        # verified. Never issue unjoin on an ambiguous observation.
        if self._joined:
            self._group_uncertain = True
            self._recovery_url = url
        if skip_queue_cleanup:
            # The network failure is already established. Do not block the
            # sole control worker on more SOAP requests or retry this block
            # against a potentially changed queue on a later PLAY.
            block, self._queue_block = self._queue_block, None
            if block is not None:
                total = len(block['urls'])
                print(f'[player] queue cleanup skipped: 0/{total} removals confirmed; '
                      'Sonos status unavailable; entries may need manual removal', flush=True)
            if self.status_hook is not None:
                self.status_hook()
        else:
            self._drop_queue_entry(player)

    def play(self, uid=None, members=None):
        """Start the selected track on speaker ``uid`` (plus group ``members``).

        Raises:
            ValueError: the player is not stopped.
            RuntimeError: a speaker check or the start failed.
        """
        play_entered = time.monotonic()
        toc_checked_for_this_play, self.toc_checked_for_next_play = (
            self.toc_checked_for_next_play, None)
        recovering = (self.state.mode == Mode.ERROR and
                      bool(self._joined or self._group_uncertain) and
                      bool(self._recovery_url))
        if self.state.mode != Mode.STOPPED and not recovering:
            raise ValueError('PLAY requires STOPPED')
        if not self.state.track_numbers:
            raise ValueError('PLAY requires a disc')
        candidate = uid if uid is not None else self.uid
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError('PLAY requires target UID')
        wanted = groups.normalize_members(candidate, members)
        if recovering or self._group_uncertain:
            if not self._recover_pending_group_for_play():
                raise RuntimeError('group cleanup uncertain; manual recovery required (stop or ungroup speakers in Sonos app before PLAY)')
            if recovering:
                self.reset()
        retained = bool(self._joined) and candidate == self.uid and wanted == self._group_members
        if self._joined and not retained:
            raise RuntimeError('retained group must be resolved before changing target')
        playback_target_speaker = (self._verify_retained_group(candidate) if retained
                                   else self._verify_releasing_leftover(candidate, wanted))
        member_players = {}
        if wanted and not retained:
            member_players = self.find_many(sorted(wanted))
            if set(member_players) != set(wanted):
                raise RuntimeError('member discovery incomplete')
            for member_uid, member in member_players.items():
                groups.require_member_ready_releasing(
                    member, member_uid, self.remembered_group())
        host = (self.route(playback_target_speaker.ip_address) if self.route is not None
                else self.host)
        # A new server lifetime must never reuse an earlier audio resource.
        session_id = uuid4().hex
        url = track_stream_url(host, self.port, self.state.selected_track,
                               session_id=session_id)
        self.server.close()
        # Publish STARTING before the potentially long, synchronous PCM prebuffer.
        # No Sonos command has been sent and ownership is not claimed here.
        self.state = self.state.start_requested()
        self._sonos_read_failure_since = None
        self._last_playing_position = None
        self._display_progress = None
        self._display_progress_poll_at = None
        if self.status_hook is not None:
            self.status_hook()
        player = None   # set once the speaker is verified; the error path checks it
        try:
            meta = self.metadata_snapshot
            cover = meta.get('cover_file') if isinstance(meta, dict) else None
            cover_path = cover_route(cover) and cover
            # Whole disc as a block in the Sonos queue, unless shuffle/repeat
            # is on or [sonos] use_queue = false.
            block = self.use_queue and queue_allowed(playback_target_speaker)
            server_options = {'session_id': session_id}
            if cover_path:
                server_options['cover'] = cover_path
            if block:
                server_options['disc'] = True
            start_pcm = None
            if self.start_buffer_for is not None:
                try:
                    start_pcm = self.start_buffer_for(self.state.selected_track)
                except Exception as exc:  # never let the buffer stop PLAY
                    print(f'[player] start buffer not used: {type(exc).__name__}', flush=True)
            if start_pcm is not None:
                server_options['start_pcm'] = start_pcm
            if toc_checked_for_this_play is not None:
                server_options['verified_toc'] = toc_checked_for_this_play
            self.server.start(self.state.selected_track, **server_options)
            pcm_ready = time.monotonic()
            player = self._verify_retained_group(candidate) if retained else self.verify(candidate)
            if wanted and not retained:
                for member_uid, member in member_players.items():
                    groups.require_member_ready(member, member_uid)
            if self.route is not None and self.route(player.ip_address) != host:
                raise RuntimeError('route to target changed during startup')
            if not self.server.alive():
                raise RuntimeError('server exited before Sonos PLAY')
            if wanted and not retained:
                try:
                    self._joined = groups.form(player, member_players)
                    self._group_coord = player
                    self._group_members = wanted
                    self._store_group()
                except groups.GroupRollbackIncomplete as rollback:
                    self._joined = rollback.remaining
                    self._group_coord = player
                    self._group_members = wanted
                    self._group_uncertain = True
                    self._recovery_url = None
                    self._store_group()
                    raise
            cover_url = (f'http://{host}:{self.port}{cover_route(cover_path)}'
                         if cover_path else None)
            didl = track_didl(url, meta, self.state.selected_track,
                              album_prefix=self.album_prefix, cover_url=cover_url,
                              duration_seconds=self._toc_duration(self.state.selected_track))
            if block:
                self._enqueue_disc(player, host, meta, cover_url, session_id=session_id)
            elif didl is not None:
                player.play_uri(url, meta=didl)
            else:
                player.play_uri(url, title=f'SonosCDPlayer Track {self.state.selected_track}')
        except BaseException as exc:
            self.server.close()
            if self._queue_block is not None and player is not None:
                self._drop_queue_entry(player)
            # A failed/ambiguous play_uri may already have changed the coordinator.
            # Never unjoin after an uncertain Sonos write without URI proof.
            if self._joined and not self._group_uncertain:
                self._group_uncertain = True
                self._recovery_url = None  # play_uri outcome is ambiguous
            self.owned_url, self.player = None, None
            self.state = self.state.failed(f'PLAY failed: {type(exc).__name__}: {exc}')
            raise
        self.uid, self.host = candidate, host
        self._group_members = wanted
        self.player, self.owned_url = player, url
        self._own_track_change_settles_until = None
        self.seen_playing = False
        self.last_transport = 'TRANSITIONING'
        self.start_monotonic = time.monotonic()
        self.stopped_since = None
        # Start timeline for the start-buffer measurements; see _log_play_timing.
        self._play_timing = (self.state.selected_track, play_entered, pcm_ready,
                             self.start_monotonic)

    def _log_play_timing(self):
        """One line per start: when the audio was ready, Sonos was told, Sonos played.

        Seconds since PLAY reached the controller (after a drive wake, which
        [drive-wake] reports). Sonos is polled, so "playing" is up to one poll late.
        """
        timing, self._play_timing = self._play_timing, None
        if timing is None:
            return
        track, entered, pcm_ready, sent = timing
        print(f'[play-timing] track={track} pcm_ready={pcm_ready - entered:.2f} '
              f'sonos_play_sent={sent - entered:.2f} '
              f'playing={time.monotonic() - entered:.2f}', flush=True)

    def pause(self):
        """Pause our own stream."""
        if self.state.mode != Mode.PLAYING or not self.seen_playing or not self.owned_url or not self.server.alive():
            raise ValueError('PAUSE requires confirmed owned PLAYING')
        player = self._follow_group(self.verify_existing())
        self.confirm_sonos_ownership(player, 'PLAYING')
        self.confirm_sonos_ownership(player, 'PLAYING')
        player.pause()
        self.state = self.state.paused()
        self.last_transport = 'PAUSED_PLAYBACK'

    def resume(self):
        """Continue our paused stream."""
        if self.state.mode != Mode.PAUSED or not self.seen_playing or not self.owned_url or not self.server.alive():
            raise ValueError('RESUME requires confirmed owned PAUSED')
        player = self._follow_group(self.verify_existing())
        self.confirm_sonos_ownership(player, 'PAUSED_PLAYBACK')
        self.confirm_sonos_ownership(player, 'PAUSED_PLAYBACK')
        player.play()
        self.state = self.state.resumed()
        self.last_transport = 'PLAYING'

    def playpause(self, uid=None, members=None):
        """PLAY when stopped, otherwise toggle pause."""
        if (self.state.mode == Mode.STOPPED or
                (self.state.mode == Mode.ERROR and self._recovery_url
                 and (self._joined or self._group_uncertain))):
            return self.play(uid, members)
        if uid is not None and uid != self.uid:
            raise ValueError('PLAYPAUSE target UID mismatch')
        if self.state.mode == Mode.PLAYING:
            return self.pause()
        if self.state.mode == Mode.PAUSED:
            return self.resume()
        raise ValueError('PLAYPAUSE forbidden in current mode')

    def _stop_owned(self, *, keep_group=False):
        if self.state.mode not in (Mode.PLAYING, Mode.PAUSED) or not self.seen_playing or not self.owned_url:
            raise ValueError('STOP/track switch requires confirmed owned playback')
        player = self._follow_group(self.verify_existing())
        expected = 'PLAYING' if self.state.mode == Mode.PLAYING else 'PAUSED_PLAYBACK'
        self.confirm_sonos_ownership(player, expected)
        self.confirm_sonos_ownership(player, expected)
        player.stop()  # only destructive action
        old_url = self.owned_url
        self.state = self.state.natural_end()
        self.owned_url, self.player = None, None
        self.last_transport = 'STOPPED'
        self.seen_playing = False
        self.server.close()
        if not keep_group:
            # Release while the coordinator still shows our stream as proof;
            # emptying the queue first would change its URI and keep the group.
            self._release_group(owned_url=old_url)
        self._drop_queue_entry(player)
        if not keep_group and self._joined:
            self.resolve_idle_group()     # we just stopped it: it is idle

    def _back_to_first_track(self):
        """After an own STOP the next PLAY starts the CD from the beginning."""
        numbers = self.state.track_numbers
        if (self.state.mode == Mode.STOPPED and numbers
                and self.state.selected_track != numbers[0]):
            self.state = self.state.select(numbers[0])

    def stop(self):
        """Stop our own stream (after checking it twice) and release the group.

        Like a CD player, an own STOP (device button or web client) selects
        the first track again; while already stopped it does only that,
        without any Sonos action. A STOPPED reported by Sonos is not handled
        here and keeps the track (see refresh).
        """
        if self.state.mode == Mode.STOPPED:
            self._back_to_first_track()
            return
        # If Sonos already stopped during STARTING, release ONLY our local session.
        # Never issue Sonos STOP on this recovery path.
        if self.state.mode == Mode.STARTING and self.owned_url and self.player:
            player = self.verify_existing()
            if player.uid != self.uid:
                raise RuntimeError('target UID changed')
            if not groups.is_expected_group(player, self.uid, self._group_members):
                raise RuntimeError('target group changed; refusing local release')
            state = player.get_current_transport_info()['current_transport_state']
            self.last_transport = state
            if state != 'STOPPED':
                raise ValueError('startup recovery only when Sonos is already STOPPED')
            old_url = self.owned_url
            self.state = self.state.natural_end()
            self.owned_url, self.player = None, None
            self.seen_playing = False
            self.start_monotonic, self.stopped_since = None, None
            self.server.close()
            self._release_group(owned_url=old_url)   # before the queue changes
            self._drop_queue_entry(player)
            self._back_to_first_track()
            return
        self._stop_owned()
        self._back_to_first_track()

    def retarget(self, uid, members=None):
        """Change the speakers of the running playback.

        Same coordinator: members are added or removed while the music plays
        on. Another coordinator: our playback stops there and starts on the
        new speakers at the beginning of the current track.

        Raises:
            ValueError: no own playback (PLAYING or PAUSED) is running.
            RuntimeError: a speaker check failed; for members the playback
                keeps running, for a new coordinator it is in ERROR.
        """
        if self.state.mode not in (Mode.PLAYING, Mode.PAUSED) or not self.seen_playing or not self.owned_url:
            raise ValueError('speaker change requires own PLAYING or PAUSED playback')
        wanted = groups.normalize_members(uid, members)
        player = self._follow_group(self.verify_existing())
        if uid == self.uid:
            expected = 'PLAYING' if self.state.mode == Mode.PLAYING else 'PAUSED_PLAYBACK'
            self.confirm_sonos_ownership(player, expected)
            if wanted == frozenset(self._joined):
                return
            try:
                self._joined = groups.change_members(player, self._joined, wanted, self.find_many)
            finally:
                # Whatever happened, remember what Sonos reports now.
                self._adopt_group(player)
            print(f'[player] speakers changed during playback; now {len(self._joined)} member(s)',
                  flush=True)
            return
        print('[player] new coordinator chosen during playback; restarting the track there',
              flush=True)
        self._stop_owned()
        self.play(uid, sorted(wanted))

    def can_reset(self):
        """ERROR whose local session is fully released (see reset())."""
        return (self.state.mode == Mode.ERROR and not self.server.alive()
                and not self.owned_url and self.player is None
                and not self._joined and not self._group_uncertain)

    def reset(self):
        """Clear an already locally released ERROR; never contact or command Sonos."""
        if self.state.mode != Mode.ERROR:
            raise ValueError('RESET requires ERROR')
        if self.server.alive() or self.owned_url or self.player is not None:
            raise RuntimeError('RESET refused: local playback still attached')
        if self._joined or self._group_uncertain:
            raise RuntimeError('RESET refused: unresolved temporary group')
        self.state = self.state.reset_error()
        self.uid = None
        self.last_transport = 'UNKNOWN'
        self.seen_playing = False
        self.start_monotonic = self.stopped_since = None

    def recover(self):
        """STOP on an error: always return to a usable, stopped player.

        Our own stream is stopped only with the usual double URI proof; a
        failure there is logged, never retried. A temporary group that can
        still be proven ours is released normally; otherwise the player only
        forgets it and leaves the Sonos side as it is (the speakers may stay
        grouped in the Sonos app). Returns True when the error came from the
        Sonos side, so the caller also drops the speaker selection.
        """
        error = self.state.error or ''
        sonos_related = (self.state.mode == Mode.ERROR and
                         not error.startswith('stream server exited'))
        if self.owned_url and self.player is not None:
            try:
                self._stop_owned()
            except Exception as exc:
                print(f'[player] recovery: own stream not stopped ({type(exc).__name__}: {exc})',
                      flush=True)
        self.server.close()
        self.owned_url, self.player = None, None
        if self._joined:
            try:
                self.resolve_group_recovery()
            except Exception as exc:
                print(f'[player] recovery: group not released ({type(exc).__name__}: {exc})',
                      flush=True)
        if self._joined or self._group_uncertain or self._group_coord is not None:
            if self._joined:
                print(f'[player] recovery: forgetting {len(self._joined)} grouped speaker(s) '
                      'locally; Sonos left unchanged', flush=True)
            self._joined.clear()
            self._group_uncertain = False
            self._group_coord = None
            self._group_members = frozenset()
            self._recovery_url = None
            self._store_group()
        # Entries left in the queue are removed by the next PLAY (other session).
        self._queue_block = None
        if self.state.mode == Mode.ERROR:
            self.state = self.state.reset_error()
        self.uid = None
        self.last_transport = 'UNKNOWN'
        self.seen_playing = False
        self.start_monotonic = self.stopped_since = None
        self._back_to_first_track()
        print(f'[player] recovery done: {self.status()}', flush=True)
        return sonos_related

    def force_stop(self, uid, *, discover=None):
        """Explicit emergency action: stop selected solo speaker without URI proof.

        Never affects a group. Never chooses a device implicitly. No retries.
        The operator intentionally overrides the normal owned-stream restriction.
        """
        from sonoscdplayer.sonos.speaker_checks import find_speaker
        if not uid:
            raise ValueError('force STOP requires explicit target UID')
        if self.owned_url and self.uid != uid:
            raise RuntimeError('another target has active local session; force STOP refused')
        speaker = (discover or find_speaker)(uid)
        for _ in range(2):
            if speaker.uid != uid:
                raise RuntimeError('force STOP UID mismatch')
            group = speaker.group
            members = groups.visible_members(group)
            if (len(members) != 1 or members[0].uid != uid
                    or group.coordinator.uid != uid):
                raise RuntimeError('force STOP blocked: target not a solo coordinator')
        # This action CAN stop unrelated playback on the explicitly selected solo
        # speaker. Caller must request --force; never use it automatically.
        speaker.stop()
        self.last_transport = 'STOPPED'
        if self.uid == uid and self.owned_url:
            self.server.close()
            self.owned_url, self.player = None, None
            self.seen_playing = False
            self.start_monotonic, self.stopped_since = None, None
            if self.state.mode in (Mode.STARTING, Mode.PLAYING):
                self.state = self.state.natural_end()
            elif self.state.mode == Mode.ERROR:
                self.state = self.state.reset_error()
        # _fail() already detached the original session. A successful, explicit
        # emergency STOP still permits recovery from that released ERROR state.
        if (self.state.mode == Mode.ERROR and not self.server.alive()
                and self.owned_url is None and self.player is None):
            self.reset()

    def change(self, direction):
        """Go to the 'next' or 'previous' track, playing or stopped."""
        if direction not in ('next', 'previous'):
            raise ValueError('invalid direction')
        if self.state.mode == Mode.STOPPED:
            self.state = (self.state.next_track() if direction == 'next'
                          else self.state.previous_track())
            return
        if self.state.mode not in (Mode.PLAYING, Mode.PAUSED):
            raise ValueError('track switch requires STOPPED or confirmed owned playback')
        old = self.state.selected_track
        numbers = self.state.track_numbers
        selected_position = numbers.index(old)
        index = (min(selected_position + 1, len(numbers)-1) if direction == 'next'
                 else max(selected_position - 1, 0))
        new = numbers[index]
        if new == old:
            print('[player] already at disc boundary', flush=True)
            return
        if self._queue_block:
            self._jump_in_block(new)
            return
        members = self._group_members
        self._stop_owned(keep_group=bool(members))
        self.state = self.state.select(new)
        try:
            self.play(members=members)
        except BaseException:
            # The previous track has already been stopped. The next PLAY may
            # have failed before or after a Sonos write; never blindly unjoin.
            # Preserve every joined member for explicit recovery inspection.
            if self._joined:
                self._group_uncertain = True
                self._recovery_url = None
            raise

    def _jump_in_block(self, track):
        """NEXT/PREVIOUS on the device while our block plays: move within it."""
        if not self.seen_playing or not self.owned_url:
            raise ValueError('track switch requires confirmed owned playback')
        player = self.verify_existing()
        ensure_soco_speaker_info_cache(player)
        expected = 'PLAYING' if self.state.mode == Mode.PLAYING else 'PAUSED_PLAYBACK'
        self.confirm_sonos_ownership(player, expected)
        self.confirm_sonos_ownership(player, expected)
        block = self._queue_block
        index = block['tracks'].index(track)
        position = block['first'] + index
        if not queue_item_is_ours(player, position, block['urls'][index],
                                  propagate_read_errors=True):
            raise RuntimeError('queue destination changed; refusing track switch')
        measure_network('queue_play', lambda: play_queue_position(player, position))
        self.owned_url = block['urls'][index]
        self._own_track_change_settles_until = (time.monotonic()
                                                + OWN_TRACK_CHANGE_SETTLE_SECONDS)
        self.state = self.state.followed(track)
        if self.state.mode == Mode.PAUSED:
            self.state = self.state.resumed()   # play_queue_position starts playback
        self._display_progress = None
        self._display_progress_poll_at = None
        self.last_transport = 'TRANSITIONING'

    def apply_command(self, line):
        """Carry out a simple command from the service: play, pause, resume,
        playpause, stop, next, previous or "select N".

        Raises:
            ValueError: unknown command.
        """
        tokens = line.strip().lower().split()
        name = tokens[0] if tokens else ''
        if name == 'play' and len(tokens) == 1:
            self.play()
        elif name == 'pause' and len(tokens) == 1:
            self.pause()
        elif name == 'resume' and len(tokens) == 1:
            self.resume()
        elif name == 'playpause' and len(tokens) == 1:
            self.playpause()
        elif name == 'stop' and len(tokens) == 1:
            self.stop()
        elif name in ('next', 'previous') and len(tokens) == 1:
            self.change(name)
        elif name == 'select' and len(tokens) == 2 and tokens[1].isdigit():
            self.state = self.state.select(int(tokens[1]))
        else:
            raise ValueError(f'unknown command: {line.strip()!r}')

    def shutdown_owned(self, policy='stop_owned'):
        """Best-effort shutdown; NEVER stop Sonos without two fresh URI proofs.

        No assumption is made about STARTING, ERROR, a changed group, or a
        changed URI.  The server is closed by close() in the caller's finally.
        """
        if policy not in ('stop_owned', 'leave_playing'):
            raise ValueError('unknown shutdown policy')
        if policy == 'leave_playing':
            return {'action': 'left_playing', 'reason': 'configured policy'}
        if not self.owned_url or self.player is None:
            return {'action': 'nothing_to_stop'}
        if self.state.mode not in (Mode.PLAYING, Mode.PAUSED) or not self.seen_playing:
            return {'action': 'not_stopped', 'reason': 'playback never confirmed'}
        try:
            player = self.verify_existing()
            expected = 'PLAYING' if self.state.mode == Mode.PLAYING else 'PAUSED_PLAYBACK'
            self.confirm_sonos_ownership(player, expected)
            self.confirm_sonos_ownership(player, expected)
            player.stop()
        except Exception as exc:
            return {'action': 'not_stopped',
                    'reason': f'{type(exc).__name__}: {exc}'}
        old_url = self.owned_url
        self.last_transport = 'STOPPED'
        self.state = self.state.natural_end()
        self.owned_url, self.player = None, None
        self.seen_playing = False
        released = self._release_group(owned_url=old_url)   # before the queue changes
        self._drop_queue_entry(player)
        if not released:
            return {'action': 'stopped_owned_group_cleanup_pending'}
        return {'action': 'stopped_owned'}

    @staticmethod
    def sonos_live_status(uid, *, discover=None):
        """Read-only inspection; never attaches or changes playback ownership."""
        from sonoscdplayer.sonos.speaker_checks import find_speaker
        if not isinstance(uid, str) or not uid:
            raise ValueError('explicit UID required')
        player = (discover or find_speaker)(uid)
        if player.uid != uid:
            raise RuntimeError('live status target UID mismatch')
        group = player.group
        members = groups.visible_members(group)
        is_solo = (len(members) == 1 and members[0].uid == uid
                   and group.coordinator.uid == uid)
        transport = player.get_current_transport_info()['current_transport_state']
        uri = player.get_current_track_info().get('uri')
        return {'target_uid': uid, 'transport': transport, 'solo': is_solo,
                'uri_present': bool(uri),
                'player_stream_uri': isinstance(uri, str) and '/track/' in uri and uri.endswith('.wav')}
 
    def close(self):
        """Stop the track server; never sends a Sonos STOP."""
        self.server.close()


def _log_release(outcome):
    """One journal line per group release: how many left, why others stayed."""
    if not outcome:
        return
    counts = {}
    for value in outcome.values():
        counts[value] = counts.get(value, 0) + 1
    print('[sonos] group release: ' + ', '.join(f'{released_count} {what}'
                                                for what, released_count in sorted(counts.items())),
          flush=True)
