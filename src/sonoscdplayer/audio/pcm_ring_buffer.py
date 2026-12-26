"""The RAM buffer between the CD reader and the HTTP clients.

A ring of fixed size ([streaming] max_buffer_mib in player.toml). The CD
reader writes PCM into it; each HTTP client is a consumer that reads from its
own position. Nothing is written to disk.

Offsets are absolute byte positions in one PCM stream. Old PCM survives
consumption until the next write actually needs its space. Full-buffer writes
may only evict bytes already passed by every active consumer. A pinned oldest
consumer causes backpressure instead of data loss.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
import time
import tomllib

PCM_FRAME_BYTES = 4  # 16-bit stereo
MIB = 1024 * 1024


class ConsumerRemoved(ValueError):
    """The consumer was removed (unknown or preempted); its request must end."""


class BufferErrorBase(Exception):
    """Base class of the buffer's errors."""


class DataExpired(BufferErrorBase):
    """The requested PCM offset is no longer in the bounded buffer."""


class BufferClosed(BufferErrorBase):
    """The buffer was closed; no more data will come."""


class BufferTimeout(BufferErrorBase):
    """No data (or no space) became available within the timeout."""


# The player is designed and tested for at least this PCM budget.
MIN_BUFFER_MIB = 16
MAX_BUFFER_MIB = 512


@dataclass(frozen=True)
class StreamingConfig:
    """The ``[streaming]`` section of player.toml."""
    max_buffer_mib: int

    @classmethod
    def load(cls, path: str | Path) -> "StreamingConfig":
        """Read and validate ``[streaming]``; raises ValueError."""
        with open(path, "rb") as config_file:
            config = tomllib.load(config_file)
        section = config.get("streaming")
        if not isinstance(section, dict) or "max_buffer_mib" not in section:
            raise ValueError("Missing [streaming].max_buffer_mib")
        value = section["max_buffer_mib"]
        if type(value) is not int or not MIN_BUFFER_MIB <= value <= MAX_BUFFER_MIB:
            raise ValueError("max_buffer_mib must be an integer from "
                             f"{MIN_BUFFER_MIB} to {MAX_BUFFER_MIB}")
        return cls(max_buffer_mib=value)

    @property
    def capacity_bytes(self) -> int:
        """Buffer size in bytes."""
        return self.max_buffer_mib * MIB


class PCMRing:
    """Ring buffer with one writer (the CD reader) and several consumers.

    Consumers register with ``register()`` and read with ``read()``. A full
    buffer makes the writer wait until the slowest consumer has moved on.
    """

    def __init__(self, capacity_bytes: int):
        if type(capacity_bytes) is not int or capacity_bytes < PCM_FRAME_BYTES or capacity_bytes % PCM_FRAME_BYTES:
            raise ValueError("capacity_bytes must be a positive multiple of four")
        # The only persistent allocation holding PCM: exactly capacity_bytes.
        self._buffer = bytearray(capacity_bytes)
        self.capacity = capacity_bytes
        self._start = 0  # oldest retained absolute PCM offset
        self._end = 0  # one past newest PCM offset
        self._consumer_offsets: dict[int, int] = {}
        self._next_consumer_id = 1
        self._finished = False
        self._error: str | None = None
        self._buffer_changed = threading.Condition()
        # Diagnostics only; no additional PCM allocations.
        self._producer_wait_count = 0
        self._producer_wait_seconds = 0.0
        self._consumer_wait_count = 0
        self._consumer_wait_seconds = 0.0
        self._consumer_wait_max_seconds = 0.0

    def reset_for_replay(self, offset: int = 0) -> None:
        """Reuse the exact existing PCM allocation for a new track generation.

        Caller must hold the generation admission lock and guarantee that the
        old CD reader is terminated and all HTTP cursors have unregistered.
        """
        with self._buffer_changed:
            if not self._finished or self._consumer_offsets:
                raise BufferClosed('cannot reset ring while producer or readers active')
            if type(offset) is not int or offset < 0 or offset % PCM_FRAME_BYTES:
                raise ValueError('replay offset must be PCM-frame aligned')
            self._start = self._end = offset
            self._finished = False
            self._error = None
            self._producer_wait_count = 0
            self._producer_wait_seconds = 0.0
            self._consumer_wait_count = 0
            self._consumer_wait_seconds = 0.0
            self._consumer_wait_max_seconds = 0.0
            self._buffer_changed.notify_all()

    @property
    def stats(self) -> dict:
        """Positions and fill level, for the log."""
        with self._buffer_changed:
            return {"capacity_bytes": self.capacity, "oldest_offset": self._start,
                    "next_offset": self._end, "retained_bytes": self._end-self._start,
                    "readers": len(self._consumer_offsets), "finished": self._finished,
                    "error": self._error}

    @property
    def diagnostics(self) -> dict:
        """Detailed state including every consumer, for the log."""
        with self._buffer_changed:
            return {
                "capacity_bytes": self.capacity,
                "oldest_offset": self._start,
                "next_offset": self._end,
                "retained_bytes": self._end - self._start,
                "reader_offsets": dict(self._consumer_offsets),
                "producer_wait_count": self._producer_wait_count,
                "producer_wait_ms": round(self._producer_wait_seconds * 1000, 3),
                "consumer_wait_count": self._consumer_wait_count,
                "consumer_wait_ms": round(self._consumer_wait_seconds * 1000, 3),
                "consumer_wait_max_ms": round(self._consumer_wait_max_seconds * 1000, 3),
                "finished": self._finished, "error": self._error,
            }

    def register(self, offset: int = 0) -> int:
        """Add a consumer starting at ``offset``; return its id."""
        if type(offset) is not int or offset < 0 or offset % PCM_FRAME_BYTES:
            raise ValueError("reader offset must be a nonnegative PCM-frame-aligned byte offset")
        with self._buffer_changed:
            if offset < self._start:
                raise DataExpired(f"offset {offset} has expired; oldest is {self._start}")
            if self._finished and offset > self._end:
                raise ValueError("reader offset beyond finished stream")
            consumer_id = self._next_consumer_id
            self._next_consumer_id += 1
            self._consumer_offsets[consumer_id] = offset
            self._buffer_changed.notify_all()
            return consumer_id

    def reopen(self) -> None:
        """Continue a stopped producer's data: keep every retained byte and
        let a new producer append at the current end.

        Caller holds the generation lock; the old producer has exited and no
        consumer is attached.
        """
        with self._buffer_changed:
            if not self._finished or self._consumer_offsets:
                raise BufferClosed('cannot reopen ring while producer or readers active')
            self._finished = False
            self._error = None
            self._buffer_changed.notify_all()

    def consumer_ids(self) -> tuple[int, ...]:
        """Ids of the registered consumers."""
        with self._buffer_changed:
            return tuple(self._consumer_offsets)

    def unregister(self, consumer_id: int) -> None:
        """Remove a consumer; its space can be reused."""
        with self._buffer_changed:
            self._consumer_offsets.pop(consumer_id, None)
            self._buffer_changed.notify_all()

    def write(self, pcm_bytes: bytes, timeout: float | None = None) -> None:
        """Write frame-aligned data, blocking if an active consumer pins old bytes.

        Supply bounded chunks from the CD reader (e.g. 58,800 bytes). A timeout
        raises BufferTimeout rather than consuming extra memory or dropping audio.
        """
        if len(pcm_bytes) % PCM_FRAME_BYTES:
            raise ValueError("PCM write must end at a frame boundary")
        deadline = None if timeout is None else time.monotonic() + timeout
        position = 0
        with self._buffer_changed:
            while position < len(pcm_bytes):
                if self._finished:
                    raise BufferClosed("buffer already finished")
                free = self.capacity - (self._end - self._start)
                if free == 0:
                    # Evict only when space is REQUIRED, preserving replay history.
                    # An active consumer pins all data at or after its cursor.
                    evict_limit = (min(self._consumer_offsets.values())
                                   if self._consumer_offsets else self._end)
                    evictable = evict_limit - self._start
                    if evictable > 0:
                        # Free enough space for this bounded write, but do not
                        # eagerly advance past the bytes actually needed.
                        needed = min(len(pcm_bytes) - position, self.capacity)
                        self._start += min(evictable, needed)
                        free = self.capacity - (self._end - self._start)
                    else:
                        remaining = None if deadline is None else deadline - time.monotonic()
                        if remaining is not None and remaining <= 0:
                            raise BufferTimeout("ring full: slow or stalled reader")
                        self._producer_wait_count += 1
                        wait_start = time.monotonic()
                        try:
                            self._buffer_changed.wait(remaining)
                        finally:
                            self._producer_wait_seconds += time.monotonic() - wait_start
                        continue
                amount = min(len(pcm_bytes)-position, free)
                amount -= amount % PCM_FRAME_BYTES
                ring_position = self._end % self.capacity
                first = min(amount, self.capacity-ring_position)
                incoming = memoryview(pcm_bytes)
                self._buffer[ring_position:ring_position+first] = incoming[position:position+first]
                if first < amount:
                    self._buffer[0:amount-first] = incoming[position+first:position+amount]
                self._end += amount
                position += amount
                self._buffer_changed.notify_all()

    def wait_ahead(self, consumer_id: int, min_bytes: int, timeout: float | None = None) -> int:
        """Wait for a minimum number of unread bytes without copying PCM.

        This does not advance the consumer. A finished stream with fewer than
        min_bytes remaining is allowed to continue with the remainder, but
        a failed producer raises BufferClosed rather than advertising 200.
        """
        if type(min_bytes) is not int or min_bytes < 4 or min_bytes % 4:
            raise ValueError("min_bytes must be a positive multiple of four")
        if min_bytes > self.capacity:
            raise ValueError("prebuffer exceeds ring capacity")
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._buffer_changed:
            while True:
                if consumer_id not in self._consumer_offsets:
                    raise ConsumerRemoved("unknown reader")
                offset = self._consumer_offsets[consumer_id]
                if offset < self._start:
                    raise DataExpired("reader data expired")
                available = self._end - offset
                if self._finished:
                    if self._error:
                        raise BufferClosed(self._error)
                    return available
                if available >= min_bytes:
                    return available
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise BufferTimeout("waiting for initial PCM prebuffer")
                self._consumer_wait_count += 1
                started = time.monotonic()
                try:
                    self._buffer_changed.wait(remaining)
                finally:
                    elapsed = time.monotonic() - started
                    self._consumer_wait_seconds += elapsed
                    self._consumer_wait_max_seconds = max(self._consumer_wait_max_seconds, elapsed)

    def read(self, consumer_id: int, max_bytes: int, timeout: float | None = None) -> bytes:
        """Up to ``max_bytes`` for this consumer; b'' at the end of the stream.

        Raises:
            BufferTimeout, DataExpired, ConsumerRemoved.
        """
        if type(max_bytes) is not int or max_bytes < PCM_FRAME_BYTES or max_bytes % PCM_FRAME_BYTES:
            raise ValueError("max_bytes must be a positive multiple of four")
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._buffer_changed:
            while True:
                if consumer_id not in self._consumer_offsets:
                    raise ConsumerRemoved("unknown reader")
                offset = self._consumer_offsets[consumer_id]
                if offset < self._start:
                    raise DataExpired("reader fell behind oldest retained data")
                available = self._end - offset
                if available:
                    amount = min(available, max_bytes)
                    ring_position = offset % self.capacity
                    first = min(amount, self.capacity-ring_position)
                    result = bytes(self._buffer[ring_position:ring_position+first])
                    if first < amount:
                        result += bytes(self._buffer[0:amount-first])
                    self._consumer_offsets[consumer_id] += amount
                    self._buffer_changed.notify_all()
                    return result
                if self._finished:
                    if self._error:
                        raise BufferClosed(self._error)
                    return b""  # clean EOF
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise BufferTimeout("waiting for PCM")
                self._consumer_wait_count += 1
                wait_start = time.monotonic()
                try:
                    self._buffer_changed.wait(remaining)
                finally:
                    elapsed = time.monotonic() - wait_start
                    self._consumer_wait_seconds += elapsed
                    self._consumer_wait_max_seconds = max(self._consumer_wait_max_seconds, elapsed)

    def finish(self, error: str | None = None) -> None:
        """The writer is done (or failed with ``error``); consumers drain the rest."""
        with self._buffer_changed:
            self._finished = True
            self._error = error
            self._buffer_changed.notify_all()
