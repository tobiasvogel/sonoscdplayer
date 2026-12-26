"""Minimal web client with no external CSS, JS or Python dependencies.

The web service never opens the drive or talks to Sonos. All active commands
are forwarded to the player's private Unix socket. Metadata editing and
configuration overlays are separate follow-up slices, not simulated writes.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
from urllib.parse import urlsplit, parse_qs

from .player_client import PlayerClient, PlayerUnavailable, command_payload, metadata_edit_payload, release_payload, cover_payload, library_payload, library_manage_payload, library_maintenance_payload
from .cover_upload import stage_upload, discard_upload
from sonoscdplayer.metadata.manual_cover import MAX_UPLOAD_BYTES
from sonoscdplayer.metadata.cover_preferences import read_cover_preferences
from .cover_storage import cover_storage_snapshot
from .cover_file import read_player_cover
from . import display_backup
from .library_upload import stage_archive, discard_archive
from sonoscdplayer.metadata import library_transfer
from .http_server import BoundedHTTPServer
from .state import WebPreferences
from .dashboard_projection import public_dashboard, public_release_detail
from .library_projection import public_library
from .settings_read import settings_snapshot, SettingsUnavailable, _document, MAX_CONFIG_BYTES
from sonoscdplayer.system import config_paths
from sonoscdplayer.system.private_details import without_private_details
from sonoscdplayer.system.state_files import default_state_dir
from sonoscdplayer.ui.language_state import UiState, LanguageConflict
from sonoscdplayer.ui.cover_state import save_cover_mode, CoverConflict
from sonoscdplayer.hardware.inputs.event_engine import load_config as load_input_config
from sonoscdplayer.hardware.inputs.input_settings_write import (
    update_input_settings, InputSettingsConflict,
)
from sonoscdplayer.player.playback_settings import (FIELDS as PLAYBACK_FIELDS, valid as playback_valid,
                                                    update as update_playback, SettingsConflict)
from .i18n import (web_catalog, web_message, metadata_error_message,
                   player_rejection_message)


STATIC = Path(__file__).resolve().parent / 'static'
MAX_BODY = 4096


def public_status(response: dict) -> dict:
    """Publish state without private UIDs, absolute cover paths or raw logs."""
    state = response.get('state', {})
    if not isinstance(state, dict):
        state = {}
    # A defensive, explicit projection avoids exposing new private status keys.
    player = state.get('player') or {}
    disc = state.get('disc') or {}
    metadata = state.get('metadata') or {}
    progress = state.get('progress') or {}
    sonos = state.get('sonos') or {}
    rejection = state.get('last_rejection') or {}
    if not isinstance(player, dict): player = {}
    if not isinstance(disc, dict): disc = {}
    if not isinstance(metadata, dict): metadata = {}
    if not isinstance(progress, dict): progress = {}
    if not isinstance(sonos, dict): sonos = {}
    if not isinstance(rejection, dict): rejection = {}
    reason = without_private_details(str(rejection.get('reason') or ''))
    return {
        'ok': bool(response.get('ok')),
        'player': {'mode': player.get('mode'), 'track': player.get('track'),
                   'track_count': player.get('track_count'),
                   'error': True if player.get('error') else None},  # text added per language
        'disc': {field_name: disc.get(field_name) for field_name in ('mode', 'track_count')},
        'metadata': {field_name: metadata.get(field_name) for field_name in (
                     'album', 'artist', 'track_title', 'track_artist', 'match_status',
                     'cdtext_status', 'lookup_status', 'cover_manual', 'cover_seq',
                     'cover_error')},
        'has_cover': bool(metadata.get('cover_file')),
        'progress': {field_name: progress.get(field_name) for field_name in (
                     'elapsed_seconds', 'duration_seconds', 'position', 'duration', 'elapsed',
                     'total')},
        'sonos': {field_name: sonos.get(field_name)
                  for field_name in ('transport', 'owned', 'group_cleanup_pending')},
        'target_rev': state.get('target_rev'),
        'last_rejection': {'seq': rejection.get('seq'), 'reason': reason[:160]},
    }


def allowed_browser_write(headers):
    """Reject cross-origin browser writes; keep non-browser REST clients working.

    This is browser CSRF hardening, not authentication of LAN clients.
    """
    site = headers.get('Sec-Fetch-Site')
    if site is not None and site not in ('same-origin', 'none'):
        return False
    origin = headers.get('Origin')
    if origin is None:
        return True
    try:
        parsed = urlsplit(origin)
        return (parsed.scheme == 'http' and parsed.netloc == headers.get('Host')
                and not parsed.path and not parsed.query and not parsed.fragment
                and parsed.username is None and parsed.password is None)
    except ValueError:
        return False


def make_handler(player: PlayerClient, preferences: WebPreferences):
    """Build an HTTP handler that can be exercised against a fake player."""
    settings_write_lock = threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        server_version = 'SonosCDPlayerWeb'
        sys_version = ''

        def log_message(self, _format, *_args):
            # No URLs, speaker names, user input or secrets in the journal.
            pass

        def _json(self, code, payload):
            # Public errors are locale keys, resolved from the display catalogs.
            # Internal exception strings and filesystem details are never sent.
            if isinstance(payload, dict) and isinstance(payload.get('error'), str) and \
                    payload['error'].startswith('web.api.'):
                payload = {**payload, 'error': web_message(preferences.path.parent, payload['error'])}
            response_bytes = json.dumps(payload, ensure_ascii=False,
                                        separators=(',', ':')).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(response_bytes)))
            self.end_headers()
            self.wfile.write(response_bytes)

        def _file(self, file_bytes: bytes, kind: str):
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header('Content-Length', str(len(file_bytes)))
            self.end_headers()
            self.wfile.write(file_bytes)

        def _library_export(self):
            # Built in a temporary file: covers may add up to the cover budget.
            try:
                with tempfile.TemporaryFile() as archive:
                    library_transfer.export_installed(archive)
                    size = archive.tell()
                    archive.seek(0)
                    name = time.strftime('sonoscdplayer-library-%Y-%m-%d.zip')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/zip')
                    self.send_header('Content-Disposition', f'attachment; filename="{name}"')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('X-Content-Type-Options', 'nosniff')
                    self.send_header('Content-Length', str(size))
                    self.end_headers()
                    shutil.copyfileobj(archive, self.wfile, 1024 * 1024)
            except (OSError, ValueError):
                return self._json(503, {'ok': False, 'error': 'web.api.library_export_failed'})

        def _library_import(self):
            if self.headers.get_content_type() not in ('application/zip', 'application/octet-stream',
                                                       'application/x-zip-compressed'):
                return self._json(415, {'ok': False, 'error': 'web.api.library_archive_required'})
            try:
                size = int(self.headers.get('Content-Length', '-1'))
            except ValueError:
                size = -1
            if not 0 < size <= library_transfer.MAX_ARCHIVE_BYTES:
                return self._json(413, {'ok': False, 'error': 'web.api.library_archive_size'})
            upload_id = None
            accepted = False
            try:
                self.connection.settimeout(60)
                upload_id = stage_archive(self.rfile, size, preferences.path.parent)
                result = player.request({'command': 'library-import', 'upload_id': upload_id},
                                        timeout=10)
                accepted = bool(result.get('ok'))
                if accepted:
                    seq = result.get('import_seq')
                    reply = (202, {'ok': True, 'queued': True,
                                   'seq': seq if type(seq) is int and seq >= 0 else None})
                else:
                    reply = (409, {'ok': False, 'error': 'web.api.library_import_rejected'})
            except (ValueError, OSError, TimeoutError):
                reply = (400, {'ok': False, 'error': 'web.api.library_archive_size'})
            except PlayerUnavailable:
                reply = (503, {'ok': False, 'error': 'web.api.outcome_unknown'})
            finally:
                # Clean up before replying: a client may act on the reply at once.
                if upload_id and not accepted:
                    discard_archive(preferences.path.parent, upload_id)
            return self._json(*reply)

        def _about(self):
            # Support details, localized here so the copied text matches the page.
            from sonoscdplayer.system import support_info
            from sonoscdplayer.ui.i18n import Translator
            from .i18n import active_language
            try:
                status = player.request({'command': 'status'}, timeout=3)
            except (PlayerUnavailable, ValueError):
                status = None
            try:
                facts = support_info.collect(status=status)
                translate = Translator(active_language(preferences.path.parent)).translate
                sections = support_info.about_sections(facts, translate)
                text = support_info.about_text(facts, translate)
            except (OSError, ValueError, KeyError):
                return self._json(503, {'ok': False, 'error': 'web.api.about_unavailable'})
            return self._json(200, {
                'ok': True, 'log_lines': support_info.LOG_LINES, 'text': text,
                'sections': [{'heading': heading, 'rows': [list(row) for row in rows]}
                             for heading, rows in sections]})

        def _about_log(self):
            from sonoscdplayer.system import support_info
            log = support_info.service_log()
            if log is None:
                return self._json(503, {'ok': False, 'error': 'web.api.log_unavailable'})
            log_bytes = log.encode('utf-8')
            name = time.strftime('sonoscdplayer-log-%Y-%m-%d-%H%M.txt')
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Disposition', f'attachment; filename="{name}"')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(log_bytes)))
            self.end_headers()
            self.wfile.write(log_bytes)

        def _display_backup(self, action):
            # Restoring rebuilds the screens and powers off: never during playback.
            if action == 'restore':
                try:
                    idle = display_backup.player_idle(player.request({'command': 'status'}, timeout=3))
                except PlayerUnavailable:
                    idle = True  # nothing to interrupt; the root helper checks again
                if not idle:
                    return self._json(409, {'ok': False, 'error': 'web.api.display_backup_busy'})
            try:
                display_backup.request(action)
            except display_backup.DisplayBackupUnavailable:
                return self._json(409, {'ok': False, 'error': 'web.api.display_backup_unavailable'})
            return self._json(202, {'ok': True, 'queued': True})

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/':
                return self._file((STATIC / 'index.html').read_bytes(), 'text/html; charset=utf-8')
            if path == '/app.js':
                return self._file((STATIC / 'app.js').read_bytes(), 'text/javascript; charset=utf-8')
            if path == '/api/i18n':
                return self._json(200, web_catalog(preferences.path.parent))
            if path == '/api/covers/storage':
                try:
                    policy = read_cover_preferences(config_paths.ui_config(),
                                                    state_dir=preferences.path.parent)
                    return self._json(200, cover_storage_snapshot(policy.budget_mb))
                except (OSError, ValueError):
                    return self._json(503, {'ok': False, 'error': 'web.api.settings_unavailable'})
            if path == '/api/settings':
                try:
                    return self._json(200, settings_snapshot(state_root=preferences.path.parent))
                except (OSError, SettingsUnavailable):
                    return self._json(503, {'ok': False, 'error': 'web.api.settings_unavailable'})
            if path == '/api/settings/runtime':
                # A dedicated RPC reads only the in-memory values loaded on startup.
                try:
                    reply = player.request({'command': 'settings-status'}, timeout=2)
                except (PlayerUnavailable, ValueError):
                    reply = None
                values = reply.get('settings') if isinstance(reply, dict) and reply.get('ok') is True else None
                if type(values) is not dict or set(values) != set(PLAYBACK_FIELDS) or any(
                        not playback_valid(field_name, value)
                        for field_name, value in values.items()):
                    values = None
                return self._json(200, {'ok': True, 'values': values})
            if path == '/api/theme':
                return self._json(200, {'theme': preferences.read()})
            if path == '/api/library/export':
                return self._library_export()
            if path == '/api/display-backup':
                return self._json(200, display_backup.snapshot())
            if path == '/api/about':
                return self._about()
            if path == '/api/about/log':
                return self._about_log()
            if path == '/api/status':
                try:
                    reply = public_status(player.request({'command': 'status'}, timeout=3))
                    if reply['player']['error']:
                        reply['player']['error'] = web_message(preferences.path.parent, 'web.api.player_error')
                    reply['metadata']['cover_error'] = metadata_error_message(
                        preferences.path.parent, reply['metadata'].get('cover_error'))
                    reply['last_rejection']['reason'] = player_rejection_message(
                        preferences.path.parent, reply['last_rejection'].get('reason'))
                    return self._json(200, reply)
                except PlayerUnavailable:
                    return self._json(503, {'ok': False, 'error': 'web.api.player_unavailable'})
            if path == '/api/dashboard':
                try:
                    dashboard = public_dashboard(player.request({'command': 'dashboard'}, timeout=3))
                    for field_name in ('edit_error', 'release_error'):
                        dashboard[field_name] = metadata_error_message(
                            preferences.path.parent, dashboard.get(field_name))
                    return self._json(200, dashboard)
                except (PlayerUnavailable, ValueError):
                    return self._json(503, {'ok': False, 'error': 'web.api.dashboard_unavailable'})
            if path == '/api/library':
                try:
                    library_response = public_library(
                        player.request({'command': 'library'}, timeout=3))
                    library = library_response['library']
                    library['error'] = metadata_error_message(
                        preferences.path.parent, library.get('error'))
                    for section in ('manage', 'maintenance', 'transfer'):
                        section_state = library.get(section)
                        if isinstance(section_state, dict):
                            section_state['error'] = metadata_error_message(
                                preferences.path.parent, section_state.get('error'))
                    return self._json(200, library_response)
                except (PlayerUnavailable, ValueError):
                    return self._json(503, {'ok': False, 'error': 'web.api.library_unavailable'})
            if path == '/api/targets':
                try:
                    result = player.request({'command': 'get-target'}, timeout=8)
                    # The UID is required to select the requested speaker, but
                    # never rendered into the display's diagnostic/error text.
                    return self._json(200 if result.get('ok') else 409, {
                        'ok': bool(result.get('ok')),
                        'target_selection': {
                            'selected': bool((result.get('target_selection') or {}).get('selected')),
                            'speakers_count': len((result.get('target_selection') or {}).get('speakers') or []),
                        },
                        'error': 'web.api.target_unavailable' if not result.get('ok') else None,
                    })
                except PlayerUnavailable:
                    return self._json(503, {'ok': False, 'error': 'web.api.player_unavailable'})
            if path == '/api/release-detail':
                try:
                    query = parse_qs(urlsplit(self.path).query, strict_parsing=True)
                    if set(query) != {'token', 'release_id'} or any(len(values) != 1 for values in query.values()):
                        raise ValueError('invalid release detail query')
                    result = player.request(release_payload({field_name: value[0] for field_name, value in query.items()},
                                                            'detail'), timeout=5)
                    if not result.get('ok'):
                        return self._json(409, {'ok': False, 'error': 'web.api.release_unavailable'})
                    return self._json(200, public_release_detail(result.get('release_detail')))
                except ValueError:
                    return self._json(400, {'ok': False, 'error': 'web.api.invalid_release_query'})
                except PlayerUnavailable:
                    return self._json(503, {'ok': False, 'error': 'web.api.player_unavailable'})
            if path == '/api/cover':
                # Only the cover supplied by the player for the inserted CD.
                # Never accept an arbitrary filesystem path from HTTP requests.
                try:
                    state = (player.request({'command': 'status'}, timeout=3).get('state') or {})
                    cover = (state.get('metadata') or {}).get('cover_file')
                    cover_bytes, kind = read_player_cover(cover)
                    return self._file(cover_bytes, kind)
                except (PlayerUnavailable, OSError, ValueError):
                    return self._json(404, {'error': 'web.api.cover_unavailable'})
            self._json(404, {'error': 'web.api.not_found'})

        def do_POST(self):
            path = urlsplit(self.path).path
            if path not in ('/api/command', '/api/theme', '/api/metadata',
                            '/api/releases/search', '/api/releases/select',
                            '/api/cover/upload', '/api/cover/remove',
                            '/api/library/query', '/api/library/detail',
                            '/api/library/manage', '/api/library/maintenance',
                            '/api/settings/playback', '/api/settings/language',
                            '/api/settings/cover', '/api/settings/input',
                            '/api/display-backup/restore', '/api/display-backup/keep',
                            '/api/library/import'):
                return self._json(404, {'error': 'web.api.not_found'})
            if not allowed_browser_write(self.headers):
                return self._json(403, {'error': 'web.api.cross_origin'})
            if path == '/api/cover/upload':
                if self.headers.get_content_type() != 'application/octet-stream':
                    return self._json(415, {'ok': False, 'error': 'web.api.image_required'})
                disc_token = self.headers.get('X-Disc-Token', '')
                try:
                    size = int(self.headers.get('Content-Length', '-1'))
                except ValueError:
                    size = -1
                if not 0 < size <= MAX_UPLOAD_BYTES:
                    return self._json(413, {'ok': False, 'error': 'web.api.image_size'})
                upload_id = None
                accepted = False
                try:
                    # Validate identity before writing even temporary bytes.
                    cover_payload({'token': disc_token, 'upload_id': '0' * 32}, 'upload')
                    self.connection.settimeout(12)
                    upload_id = stage_upload(self.rfile, size, preferences.path.parent)
                    result = player.request(cover_payload({'token': disc_token, 'upload_id': upload_id}, 'upload'), timeout=35)
                    accepted = bool(result.get('ok'))
                    if not accepted:
                        return self._json(409, {'ok': False, 'error': 'web.api.cover_rejected'})
                    return self._json(202, {'ok': True, 'queued': True})
                except (ValueError, OSError, TimeoutError):
                    return self._json(400, {'ok': False, 'error': 'web.api.invalid_image'})
                except PlayerUnavailable:
                    return self._json(503, {'ok': False, 'error': 'web.api.outcome_unknown'})
                finally:
                    if upload_id and not accepted:
                        discard_upload(preferences.path.parent, upload_id)
            if path == '/api/library/import':
                return self._library_import()
            if path.startswith('/api/display-backup/'):
                return self._display_backup(path.rsplit('/', 1)[1])
            if self.headers.get_content_type() != 'application/json':
                return self._json(415, {'error': 'web.api.json_required'})
            try:
                size = int(self.headers.get('Content-Length', '-1'))
                if not 0 <= size <= MAX_BODY:
                    raise ValueError('invalid content length')
                request_body = json.loads(self.rfile.read(size))
                if not isinstance(request_body, dict):
                    raise ValueError('JSON object required')
                if path == '/api/settings/playback':
                    with settings_write_lock:
                        config = _document(config_paths.player_config(),
                                           limit=MAX_CONFIG_BYTES, required=True)
                        revision = update_playback(config, preferences.path.parent, request_body)
                    return self._json(200, {'ok': True, 'revision': revision})
                if path == '/api/settings/language':
                    if set(request_body) != {'language', 'revision'}:
                        raise ValueError('invalid language settings fields')
                    revision = UiState(preferences.path.parent, log=lambda *_: None).save_if_revision(
                        request_body['language'], request_body['revision'])
                    return self._json(200, {'ok': True, 'revision': revision})
                if path == '/api/settings/cover':
                    if set(request_body) != {'mode', 'revision'}:
                        raise ValueError('invalid cover settings fields')
                    with settings_write_lock:
                        # Never stage an override over an invalid base configuration.
                        read_cover_preferences(config_paths.ui_config())
                        revision = save_cover_mode(preferences.path.parent, request_body['mode'], request_body['revision'])
                    return self._json(200, {'ok': True, 'revision': revision})
                if path == '/api/settings/input':
                    with settings_write_lock:
                        # Validate the complete installed wiring with the production parser.
                        base = load_input_config(config_paths.interface_config())
                        revision = update_input_settings(preferences.path.parent, base, request_body)
                    return self._json(200, {'ok': True, 'revision': revision})
                if path == '/api/theme':
                    if set(request_body) != {'theme'}:
                        raise ValueError('theme is required')
                    preferences.set_theme(request_body['theme'])
                    return self._json(200, {'ok': True, 'theme': preferences.read()})
                if path == '/api/metadata':
                    request = metadata_edit_payload(request_body)
                elif path == '/api/library/manage':
                    request = library_manage_payload(request_body)
                elif path == '/api/library/maintenance':
                    request = library_maintenance_payload(request_body)
                elif path.startswith('/api/library/'):
                    request = library_payload(request_body, path.rsplit('/', 1)[1])
                elif path == '/api/cover/remove':
                    request = cover_payload(request_body, 'remove')
                elif path.startswith('/api/releases/'):
                    request = release_payload(request_body, path.rsplit('/', 1)[1])
                else:
                    request = command_payload(request_body)
            except (SettingsConflict, LanguageConflict, CoverConflict, InputSettingsConflict):
                return self._json(409, {'ok': False, 'error': 'web.api.settings_conflict'})
            except (OSError, SettingsUnavailable):
                return self._json(503, {'ok': False, 'error': 'web.api.setting_unsaved'})
            except (ValueError, TypeError):
                return self._json(400, {'ok': False, 'error': 'web.api.invalid_input'})
            try:
                result = player.request(request, timeout=35)
            except PlayerUnavailable:
                return self._json(503, {'ok': False, 'error': 'web.api.outcome_no_retry'})
            # Hide raw player diagnostics containing installation-specific details.
            if not result.get('ok'):
                return self._json(409, {'ok': False, 'error': 'web.api.command_rejected'})
            if path in ('/api/metadata', '/api/cover/remove') or path.startswith(('/api/releases/', '/api/library/')):
                return self._json(202, {'ok': True, 'queued': True})
            return self._json(200, {'ok': True})

    return Handler


def run(argv=None):
    """Run the LAN HTTP server on port 8081 by default (no drive access)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=8081)
    parser.add_argument('--socket', default=config_paths.PLAYER_CONTROL_SOCKET)
    parser.add_argument('--state-dir', default=default_state_dir())
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error('invalid port')
    server = BoundedHTTPServer((args.host, args.port), make_handler(
        PlayerClient(args.socket), WebPreferences(args.state_dir)))
    print(f'[web] ready on port {server.server_address[1]} (LAN access only; no port forwarding)', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(run())
