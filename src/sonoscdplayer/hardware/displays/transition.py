"""Durable state machine for a cold display hardware change.

This module never activates hardware, edits TOML, builds screens or calls
systemd. The privileged coordinator must provision a private directory under
an administrator-controlled parent and perform those operations separately.
A recorded boot ID distinguishes kernel boots, not physical power removal.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import fcntl
import json
import os
from pathlib import Path
import stat
import uuid

from sonoscdplayer.hardware.displays.pins import DisplayPins


class TransitionError(ValueError):
    """Invalid or stale transition, or an unsafe state file."""


PHASES = frozenset({'confirmed', 'prepared', 'armed', 'pending_confirmation',
                    'rollback_required', 'restored'})
MAX_BYTES = 16_384
VERSION = 1
STATE_FILE = 'transition.json'
HARDWARE_FIELDS = ('controller', 'interface', 'spi_bus', 'spi_device', 'dc_pin', 'rst_pin')


def _identifier(value):
    try:
        valid = type(value) is str and str(uuid.UUID(value)) == value
    except ValueError:
        valid = False
    if not valid:
        raise TransitionError('invalid boot or transition identifier')
    return value


def _clock(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise TransitionError('invalid boot-relative clock value')
    return value


def _hardware_change(old, new):
    return any(getattr(old, key) != getattr(new, key) for key in HARDWARE_FIELDS)


@dataclass(frozen=True)
class TransitionState:
    """Last confirmed settings and, if present, an unconfirmed candidate.

    boot_id identifies the boot associated with the current transition phase.
    The deadline is a CLOCK_BOOTTIME nanosecond value for the trial boot only.
    Neither field proves which physical module is attached.
    """
    phase: str
    confirmed: DisplayPins
    candidate: DisplayPins | None = None
    transition_id: str | None = None
    boot_id: str | None = None
    deadline_ns: int | None = None

    def __post_init__(self):
        if type(self.phase) is not str or self.phase not in PHASES:
            raise TransitionError('unknown display transition phase')
        if type(self.confirmed) is not DisplayPins:
            raise TransitionError('invalid confirmed display configuration')
        if self.phase == 'confirmed':
            if any(value is not None for value in (self.candidate, self.transition_id,
                                                   self.boot_id, self.deadline_ns)):
                raise TransitionError('unexpected pending data in confirmed state')
            return
        if type(self.candidate) is not DisplayPins or not _hardware_change(self.confirmed, self.candidate):
            raise TransitionError('candidate must contain a hardware change')
        _identifier(self.transition_id)
        _identifier(self.boot_id)
        if self.phase == 'pending_confirmation':
            if _clock(self.deadline_ns) == 0:
                raise TransitionError('invalid confirmation deadline')
        elif self.deadline_ns is not None:
            raise TransitionError('deadline outside confirmation phase')


def _decode(raw):
    """Strictly parse the full versioned record; never infer missing settings."""
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise TransitionError('duplicate key in display transition state')
            result[key] = value
        return result

    def config(value):
        if type(value) is not dict or set(value) != set(DisplayPins.__dataclass_fields__):
            raise TransitionError('incomplete display configuration in transition state')
        return DisplayPins(**value)

    try:
        data = json.loads(raw, object_pairs_hook=unique_object)
        if (type(data) is not dict or set(data) != {'version', 'state'} or
                type(data['version']) is not int or data['version'] != VERSION):
            raise TransitionError('unsupported display transition state version')
        state = data['state']
        if type(state) is not dict or set(state) != set(TransitionState.__dataclass_fields__):
            raise TransitionError('invalid display transition state schema')
        state['confirmed'] = config(state['confirmed'])
        if state['candidate'] is not None:
            state['candidate'] = config(state['candidate'])
        return TransitionState(**state)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise TransitionError('invalid display transition state') from exc


class TransitionStore:
    """Serialize state changes using a private directory and an exclusive lock.

    The caller must create the directory with mode 0700, owned by its effective
    UID. Its parent must not be writable by an untrusted user. Missing state is
    distinct from corruption. A write error must stop the caller; after an
    error at replacement/fsync time it must re-read before any external action.
    """

    def __init__(self, directory):
        self.directory = Path(directory)

    @staticmethod
    def _private(fd, *, directory=False):
        info = os.fstat(fd)
        valid_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        if (not valid_type or info.st_uid != os.geteuid() or
                stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600) or
                (not directory and info.st_nlink != 1)):
            raise TransitionError('unsafe display transition directory or file')

    @contextmanager
    def _locked(self):
        directory = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self._private(directory, directory=True)
            lock = os.open('transition.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW |
                           os.O_NONBLOCK, 0o600, dir_fd=directory)
            try:
                self._private(lock)
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield directory
            finally:
                os.close(lock)
        finally:
            os.close(directory)

    def _read(self, directory):
        try:
            fd = os.open(STATE_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory)
        except FileNotFoundError:
            return None
        try:
            self._private(fd)
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                raw = stream.read(MAX_BYTES + 1)
            if not raw or len(raw) > MAX_BYTES:
                raise TransitionError('invalid display transition state size')
            return _decode(raw)
        finally:
            os.close(fd)

    def _write(self, directory, state):
        raw = (json.dumps({'version': VERSION, 'state': asdict(state)},
                          sort_keys=True, allow_nan=False) + '\n').encode('utf-8')
        if len(raw) > MAX_BYTES:
            raise TransitionError('display transition state too large')
        name = '.transition-' + uuid.uuid4().hex
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, STATE_FILE, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass

    def load(self):
        """Read the current state, or None only if the state file is absent."""
        with self._locked() as directory:
            return self._read(directory)

    def initialize(self, confirmed):
        """Record an explicitly known working configuration; never overwrite."""
        state = TransitionState('confirmed', confirmed)
        with self._locked() as directory:
            if self._read(directory) is not None:
                raise TransitionError('display transition state already exists')
            self._write(directory, state)
        return state

    def _update(self, expected, action):
        with self._locked() as directory:
            current = self._read(directory)
            if current is None or current != expected:
                raise TransitionError('stale or missing display transition state')
            updated = action(current)
            if updated != current:
                self._write(directory, updated)
            return updated

    def prepare(self, expected, candidate, *, boot_id):
        """Keep the confirmed configuration unchanged while preparing a switch."""
        _identifier(boot_id)

        def action(state):
            if state.phase != 'confirmed':
                raise TransitionError('another display transition is unfinished')
            return TransitionState('prepared', state.confirmed, candidate,
                                   str(uuid.uuid4()), boot_id)
        return self._update(expected, action)

    def cancel(self, expected):
        """Cancel only before next-boot activation has been armed."""
        def action(state):
            if state.phase != 'prepared':
                raise TransitionError('only a prepared transition can be cancelled')
            return TransitionState('confirmed', state.confirmed)
        return self._update(expected, action)

    def arm(self, expected, *, boot_id):
        """Record that the coordinator prepared the next-boot activation."""
        _identifier(boot_id)

        def action(state):
            if state.phase != 'prepared' or state.boot_id != boot_id:
                raise TransitionError('arm requires the original preparation boot')
            return replace(state, phase='armed')
        return self._update(expected, action)

    def observe_boot(self, expected, *, boot_id, now_ns, timeout_ns):
        """Allow one trial boot; an interrupted trial requires rollback.

        A repeated observation in the trial boot retains the original deadline.
        Prepared (not armed) transitions never enter the trial phase.
        """
        _identifier(boot_id)
        _clock(now_ns)
        if _clock(timeout_ns) == 0:
            raise TransitionError('confirmation timeout must be positive')

        def action(state):
            if state.phase == 'armed' and state.boot_id != boot_id:
                return replace(state, phase='pending_confirmation', boot_id=boot_id,
                               deadline_ns=_clock(now_ns + timeout_ns))
            if state.phase == 'pending_confirmation' and (
                    state.boot_id != boot_id or now_ns >= state.deadline_ns):
                return replace(state, phase='rollback_required', boot_id=boot_id,
                               deadline_ns=None)
            return state
        return self._update(expected, action)

    def confirm(self, expected, *, boot_id, now_ns):
        """Commit only after the coordinator verifies both local visual tests.

        This storage primitive cannot independently verify user interaction.
        A late confirmation is refused even if the monitor has not run yet.
        """
        _identifier(boot_id)
        _clock(now_ns)

        def action(state):
            if (state.phase != 'pending_confirmation' or state.boot_id != boot_id or
                    now_ns >= state.deadline_ns):
                raise TransitionError('no valid confirmation window in this boot')
            return TransitionState('confirmed', state.candidate)
        return self._update(expected, action)

    def request_rollback(self, expected, *, boot_id):
        """Retain both configurations until recovery has completed."""
        _identifier(boot_id)

        def action(state):
            if state.phase not in ('armed', 'pending_confirmation', 'rollback_required'):
                raise TransitionError('no armed or active transition to roll back')
            return replace(state, phase='rollback_required', boot_id=boot_id, deadline_ns=None)
        return self._update(expected, action)

    def mark_restored(self, expected, *, boot_id):
        """Record successful restoration of next-boot settings and artifacts."""
        _identifier(boot_id)

        def action(state):
            if state.phase != 'rollback_required':
                raise TransitionError('rollback must be requested first')
            return replace(state, phase='restored', boot_id=boot_id)
        return self._update(expected, action)

    def finish_restore(self, expected, *, boot_id):
        """Complete recovery after a subsequent boot and physical verification.

        The caller, not the boot ID, must verify that the old display is back.
        """
        _identifier(boot_id)

        def action(state):
            if state.phase != 'restored' or state.boot_id == boot_id:
                raise TransitionError('restoration requires a subsequent boot')
            return TransitionState('confirmed', state.confirmed)
        return self._update(expected, action)
