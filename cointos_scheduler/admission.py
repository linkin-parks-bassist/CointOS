"""Priority-aware local admission control with SSD KV-cache snapshots.

The pool caps the number of concurrent local inference slots and holds the
excess in a priority/weight ordered wait queue.  When a higher-priority request
needs a slot it may preempt an idle (or lower-priority) active slot; that slot's
serialized KV state is written to a ``disk`` tier so the request can be restored
later instead of re-prefilling its prompt.

A queued request whose wait reaches ``max_wait_seconds`` becomes overdue and is
promoted ahead of priority ordering (oldest first); if every slot is occupied,
rebalance rotates out one unprotected active request and spills its snapshot.
An overdue promotion is protected until it receives a dispatch step so a
higher-priority requeue cannot immediately evict it again.  Queue wait survives
suspension while its agent is benched, so repeated benching cannot reset the
bound.

This module deliberately depends only on plain Python data.  The snapshot store
is duck-typed and needs ``put(key, data, tier='disk')`` plus ``get(key)`` (a
``SnapshotManager`` satisfies this).  Nothing from the ``cointos`` package is
imported here.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import heapq
import itertools
import math
from pathlib import Path
import time


DEFAULT_MAX_WAIT_SECONDS = 60.0


@dataclass(frozen=True)
class AdmissionResult:
    """Outcome of an admission attempt or a queue promotion."""

    request_id: str
    admitted: bool
    queued: bool = False
    evicted: tuple[str, ...] = ()
    restored: bool = False
    snapshot: bytes | None = None


@dataclass
class _Request:
    request_id: str
    priority: float
    sequence: int
    idle: bool = False
    snapshot: bytes | None = None
    queued_since: float | None = None
    protected: bool = False


class LocalAdmissionPool:
    """Bound concurrent local requests and queue the overflow by priority."""

    def __init__(self, max_concurrent: int = 4, snapshot_manager=None, *,
                 max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS, clock=None):
        if type(max_concurrent) is not int or max_concurrent < 1:
            raise ValueError('max_concurrent must be a positive integer')
        self.max_concurrent = max_concurrent
        self.snapshot_manager = snapshot_manager
        self.clock = clock or time.monotonic
        self.max_wait_seconds = DEFAULT_MAX_WAIT_SECONDS
        self.set_max_wait_seconds(max_wait_seconds)

        self._active: dict[str, _Request] = {}
        self._queued: dict[str, _Request] = {}
        self._heap: list[tuple[float, int, str]] = []
        self._sequence = itertools.count()
        self._spilled: set[str] = set()
        self._suspended_wait: dict[str, float] = {}

    def set_max_wait_seconds(self, max_wait_seconds: float) -> None:
        if (isinstance(max_wait_seconds, bool)
                or not isinstance(max_wait_seconds, (int, float))
                or not math.isfinite(max_wait_seconds) or max_wait_seconds <= 0):
            raise ValueError('max_wait_seconds must be a positive finite number')
        self.max_wait_seconds = float(max_wait_seconds)

    def _now(self, now=None):
        return float(self.clock() if now is None else now)

    # ------------------------------------------------------------------ API
    def acquire(
        self,
        request_id: str,
        *,
        priority: float = 1,
        idle: bool = False,
        snapshot: bytes | bytearray | None = None,
        now: float | None = None,
    ) -> AdmissionResult:
        """Admit ``request_id`` or place it on the priority wait queue."""
        self._validate(request_id, priority)
        new_priority = float(priority)
        data = bytes(snapshot) if snapshot is not None else None
        now = self._now(now)

        if request_id in self._active:
            raise ValueError(f'request is already active: {request_id!r}')
        if request_id in self._queued:
            entry = self._queued[request_id]
            entry.priority = new_priority
            entry.idle = idle
            if data is not None:
                entry.snapshot = data
            self._push(entry)
            return AdmissionResult(request_id, admitted=False, queued=True)

        entry = _Request(
            request_id=request_id,
            priority=new_priority,
            sequence=next(self._sequence),
            idle=idle,
            snapshot=data,
        )

        evicted: list[str] = []
        if len(self._active) >= self.max_concurrent:
            overdue_waiter = any(self._is_overdue(queued, now) for queued in self._queued.values())
            victim = None if overdue_waiter else self._pick_victim(new_priority)
            if victim is None:
                self._enqueue(entry, now=now)
                return AdmissionResult(request_id, admitted=False, queued=True)
            self._active.pop(victim.request_id, None)
            self._spill(victim)
            evicted.append(victim.request_id)

        return self._admit(entry, evicted=tuple(evicted), now=now)

    # Common aliases keep the call sites readable.
    submit = acquire

    def release(self, request_id: str, *, now: float | None = None) -> AdmissionResult | None:
        """Free an active slot and promote the best queued request, if any."""
        now = self._now(now)
        self._suspended_wait.pop(request_id, None)
        if request_id in self._active:
            self._active.pop(request_id, None)
            return self._promote_next(now=now)
        self._queued.pop(request_id, None)
        return None

    complete = release

    def suspend(self, request_id: str) -> bool:
        """Withdraw an active request without promoting another or spilling KV.

        Used when its owning agent is benched: the native state stays warm and
        resumable in the engine instead of being evicted to disk.  A queued
        request keeps its accrued wait across the benched window.
        """
        entry = self._active.pop(request_id, None)
        if entry is not None:
            self._suspended_wait.pop(request_id, None)
            return True
        queued = self._queued.pop(request_id, None)
        if queued is not None and queued.queued_since is not None:
            self._suspended_wait[request_id] = queued.queued_since
        return False

    def mark_served(self, request_id: str) -> bool:
        """Clear bounded-wait protection once a dispatch step has run."""
        entry = self._active.get(request_id)
        if entry is None:
            return False
        entry.protected = False
        return True

    def mark_idle(self, request_id: str, idle: bool = True) -> bool:
        """Record whether an active request is safe to preempt."""
        entry = self._active.get(request_id)
        if entry is None:
            return False
        entry.idle = bool(idle)
        return True

    def set_snapshot(self, request_id: str, snapshot: bytes | bytearray) -> bool:
        """Attach the latest serialized KV state to an active/queued request."""
        entry = self._active.get(request_id) or self._queued.get(request_id)
        if entry is None:
            return False
        entry.snapshot = bytes(snapshot)
        return True

    def spill(self, request_id: str, snapshot: bytes | bytearray | None = None) -> bool:
        """Write an active request's KV snapshot to the disk tier and free it."""
        entry = self._active.get(request_id)
        if entry is None:
            return False
        if snapshot is not None:
            entry.snapshot = bytes(snapshot)
        if not self._spill(entry):
            return False
        self._active.pop(request_id, None)
        return True

    def restore(self, request_id: str) -> bytes | None:
        """Load a previously spilled snapshot without admitting the request."""
        if request_id not in self._spilled:
            return None
        payload = self._read_snapshot(request_id)
        if payload is None:
            return None
        entry = self._active.get(request_id) or self._queued.get(request_id)
        if entry is not None:
            entry.snapshot = payload
        return payload

    def snapshot_key(self, request_id: str) -> str:
        """Stable, path-safe snapshot key for a request."""
        return 'local_' + hashlib.sha256(request_id.encode()).hexdigest()[:24]

    def is_active(self, request_id: str) -> bool:
        """Return whether ``request_id`` currently holds an active slot."""
        return request_id in self._active

    def is_queued(self, request_id: str) -> bool:
        """Return whether ``request_id`` is waiting in the admission queue."""
        return request_id in self._queued

    def contains(self, request_id: str) -> bool:
        """Return whether ``request_id`` is tracked as active or queued."""
        return request_id in self._active or request_id in self._queued

    def tracked_ids(self) -> tuple[str, ...]:
        """Return active IDs followed by queued IDs."""
        return tuple(self._active) + tuple(self._queued)

    def update_tier(self, request_id: str, *, priority: float) -> bool:
        """Update priority on an active or queued request."""
        self._validate(request_id, priority)
        new_priority = float(priority)
        entry = self._active.get(request_id)
        if entry is not None:
            entry.priority = new_priority
            return True
        entry = self._queued.get(request_id)
        if entry is not None:
            if entry.priority != new_priority:
                entry.priority = new_priority
                self._push(entry)
            return True
        return False

    def set_max_concurrent(self, max_concurrent: int) -> list[AdmissionResult]:
        """Resize the concurrency cap and promote queued work if capacity grew."""
        if type(max_concurrent) is not int or max_concurrent < 1:
            raise ValueError('max_concurrent must be a positive integer')
        self.max_concurrent = max_concurrent
        now = self._now()
        promoted: list[AdmissionResult] = []
        while len(self._active) < self.max_concurrent:
            next_result = self._promote_next(now=now)
            if next_result is None:
                break
            promoted.append(next_result)
        return promoted

    def rebalance(self, now: float | None = None) -> list[AdmissionResult]:
        """Promote queued work for free slots, overdue wait and priority.

        At most one rotation per call replaces one unprotected active request;
        the caller must account for its evicted IDs (release their resident and
        requeue them) exactly like an eviction from ``acquire``.
        """
        now = self._now(now)
        promoted: list[AdmissionResult] = []
        while len(self._active) < self.max_concurrent:
            result = self._promote_next(now=now)
            if result is None:
                return promoted
            promoted.append(result)
        if not self._queued or not self._active:
            return promoted
        overdue = [entry for entry in self._queued.values() if self._is_overdue(entry, now)]
        if overdue:
            candidate = min(overdue, key=lambda entry: (entry.queued_since, entry.sequence, entry.request_id))
            victim = self._rotation_victim()
            if victim is None:
                return promoted
        else:
            candidate = victim = None
            for queued in self._ordered_queue():
                possible = self._pick_victim(queued.priority)
                if possible is not None:
                    candidate, victim = queued, possible
                    break
            if candidate is None:
                return promoted
        self._queued.pop(candidate.request_id, None)
        self._active.pop(victim.request_id, None)
        self._spill(victim)
        promoted.append(self._admit(candidate, evicted=(victim.request_id,), now=now))
        return promoted

    def status(self) -> dict:
        """Small serializable view used by telemetry and tests."""
        return {
            'max_concurrent': self.max_concurrent,
            'active': len(self._active),
            'queued': len(self._queued),
            'active_ids': list(self._active),
            'queued_ids': [entry.request_id for entry in self._ordered_queue()],
        }

    # ------------------------------------------------------------- internals
    @staticmethod
    def _validate(request_id: str, priority: float) -> None:
        if not isinstance(request_id, str) or not request_id:
            raise ValueError('request_id must be a nonempty string')
        if (isinstance(priority, bool) or not isinstance(priority, (int, float))
                or not math.isfinite(priority) or priority <= 0):
            raise ValueError('priority must be a positive finite number')

    def _ordered_queue(self) -> list[_Request]:
        return sorted(
            self._queued.values(),
            key=lambda entry: (-entry.priority, entry.sequence),
        )

    def _is_overdue(self, entry: _Request, now: float) -> bool:
        since = entry.queued_since
        return (isinstance(since, (int, float)) and not isinstance(since, bool)
                and math.isfinite(since) and now - since >= self.max_wait_seconds)

    def _push(self, entry: _Request) -> None:
        heapq.heappush(
            self._heap,
            (-entry.priority, entry.sequence, entry.request_id),
        )

    def _enqueue(self, entry: _Request, *, now: float) -> None:
        entry.queued_since = self._suspended_wait.pop(entry.request_id, now)
        entry.protected = False
        self._queued[entry.request_id] = entry
        self._push(entry)

    def _pop_next(self, *, now: float) -> _Request | None:
        overdue = [entry for entry in self._queued.values() if self._is_overdue(entry, now)]
        if overdue:
            entry = min(overdue, key=lambda item: (item.queued_since, item.sequence, item.request_id))
            self._queued.pop(entry.request_id, None)
            return entry
        while self._heap:
            neg_priority, sequence, request_id = heapq.heappop(self._heap)
            entry = self._queued.get(request_id)
            if (
                entry is not None
                and entry.sequence == sequence
                and neg_priority == -entry.priority
            ):
                del self._queued[request_id]
                return entry
        return None

    def _promote_next(self, *, now: float) -> AdmissionResult | None:
        while len(self._active) < self.max_concurrent:
            entry = self._pop_next(now=now)
            if entry is None:
                return None
            return self._admit(entry, evicted=(), now=now)
        return None

    def _admit(self, entry: _Request, *, evicted: tuple[str, ...], now: float) -> AdmissionResult:
        restored, payload = self._take_snapshot(entry.request_id)
        if payload is not None:
            entry.snapshot = payload
        was_overdue = self._is_overdue(entry, now)
        self._suspended_wait.pop(entry.request_id, None)
        entry.queued_since = None
        entry.protected = bool(was_overdue)
        self._active[entry.request_id] = entry
        return AdmissionResult(
            entry.request_id,
            admitted=True,
            evicted=evicted,
            restored=restored,
            snapshot=payload,
        )

    def _pick_victim(self, priority: float) -> _Request | None:
        # Only strictly lower-priority work may be displaced.  Idle slots are
        # preferred so running decode loops are not interrupted needlessly.
        candidates = [
            entry for entry in self._active.values()
            if entry.priority < priority and not entry.protected
        ]
        if not candidates:
            return None
        idle = [entry for entry in candidates if entry.idle]
        return min(idle or candidates, key=lambda entry: (
            entry.priority, entry.sequence))

    def _rotation_victim(self) -> _Request | None:
        candidates = [entry for entry in self._active.values() if not entry.protected]
        if not candidates:
            return None
        idle = [entry for entry in candidates if entry.idle]
        return min(idle or candidates, key=lambda entry: (
            entry.priority, entry.sequence))

    def _spill(self, entry: _Request) -> bool:
        if self.snapshot_manager is None or entry.snapshot is None:
            return False
        key = self.snapshot_key(entry.request_id)
        try:
            self.snapshot_manager.put(key, entry.snapshot, tier='disk')
        except (OSError, TypeError, ValueError):
            return False
        self._spilled.add(entry.request_id)
        return True

    def _take_snapshot(self, request_id: str) -> tuple[bool, bytes | None]:
        if request_id not in self._spilled:
            return False, None
        payload = self._read_snapshot(request_id)
        if payload is None:
            return False, None
        self._spilled.discard(request_id)
        return True, payload

    def _read_snapshot(self, request_id: str) -> bytes | None:
        if self.snapshot_manager is None:
            return None
        key = self.snapshot_key(request_id)
        try:
            getter = getattr(self.snapshot_manager, 'get', None)
            if callable(getter):
                payload = getter(key)
                if payload is None:
                    return None
                payload = bytes(payload)
            else:  # Backward-compatible duck typing for older stores.
                path = self.snapshot_manager.promote(key)
                if path is None:
                    return None
                payload = Path(path).read_bytes()
        except (OSError, KeyError, TypeError, ValueError):
            return None
        return payload
