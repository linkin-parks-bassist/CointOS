"""Priority-aware local admission control with SSD KV-cache snapshots.

The pool caps the number of concurrent local inference slots and holds the
excess in a priority/weight ordered wait queue.  When a higher-priority request
needs a slot it may preempt an idle (or lower-priority) active slot; that slot's
serialized KV state is written to a ``disk`` tier so the request can be restored
later instead of re-prefilling its prompt.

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
    priority: int
    weight: float
    sequence: int
    idle: bool = False
    snapshot: bytes | None = None


class LocalAdmissionPool:
    """Bound concurrent local requests and queue the overflow by priority."""

    def __init__(self, max_concurrent: int = 4, snapshot_manager=None):
        if type(max_concurrent) is not int or max_concurrent < 1:
            raise ValueError('max_concurrent must be a positive integer')
        self.max_concurrent = max_concurrent
        self.snapshot_manager = snapshot_manager

        self._active: dict[str, _Request] = {}
        self._queued: dict[str, _Request] = {}
        self._heap: list[tuple[int, float, int, str]] = []
        self._sequence = itertools.count()
        self._spilled: set[str] = set()

    # ------------------------------------------------------------------ API
    def acquire(
        self,
        request_id: str,
        *,
        priority: int = 0,
        weight: float = 1,
        idle: bool = False,
        snapshot: bytes | bytearray | None = None,
    ) -> AdmissionResult:
        """Admit ``request_id`` or place it on the priority wait queue."""
        self._validate(request_id, priority, weight)
        data = bytes(snapshot) if snapshot is not None else None

        if request_id in self._active:
            raise ValueError(f'request is already active: {request_id!r}')
        if request_id in self._queued:
            entry = self._queued[request_id]
            entry.priority = priority
            entry.weight = float(weight)
            entry.idle = idle
            if data is not None:
                entry.snapshot = data
            self._push(entry)
            return AdmissionResult(request_id, admitted=False, queued=True)

        entry = _Request(
            request_id=request_id,
            priority=priority,
            weight=float(weight),
            sequence=next(self._sequence),
            idle=idle,
            snapshot=data,
        )

        evicted: list[str] = []
        if len(self._active) >= self.max_concurrent:
            victim = self._pick_victim(priority, entry.weight)
            if victim is None:
                self._enqueue(entry)
                return AdmissionResult(request_id, admitted=False, queued=True)
            self._active.pop(victim.request_id, None)
            self._spill(victim)
            evicted.append(victim.request_id)

        return self._admit(entry, evicted=tuple(evicted))

    # Common aliases keep the call sites readable.
    submit = acquire

    def release(self, request_id: str) -> AdmissionResult | None:
        """Free an active slot and promote the best queued request, if any."""
        if request_id in self._active:
            self._active.pop(request_id, None)
            return self._promote_next()
        self._queued.pop(request_id, None)
        return None

    complete = release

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

    def update_tier(self, request_id: str, *, priority: int, weight: float) -> bool:
        """Update priority and weight on an active or queued request."""
        self._validate(request_id, priority, weight)
        new_weight = float(weight)
        entry = self._active.get(request_id)
        if entry is not None:
            entry.priority = priority
            entry.weight = new_weight
            return True
        entry = self._queued.get(request_id)
        if entry is not None:
            if (entry.priority, entry.weight) != (priority, new_weight):
                entry.priority = priority
                entry.weight = new_weight
                self._push(entry)
            return True
        return False

    def set_max_concurrent(self, max_concurrent: int) -> list[AdmissionResult]:
        """Resize the concurrency cap and promote queued work if capacity grew."""
        if type(max_concurrent) is not int or max_concurrent < 1:
            raise ValueError('max_concurrent must be a positive integer')
        self.max_concurrent = max_concurrent
        promoted: list[AdmissionResult] = []
        while len(self._active) < self.max_concurrent:
            next_result = self._promote_next()
            if next_result is None:
                break
            promoted.append(next_result)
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
    def _validate(request_id: str, priority: int, weight: float) -> None:
        if not isinstance(request_id, str) or not request_id:
            raise ValueError('request_id must be a nonempty string')
        if type(priority) is not int:
            raise ValueError('priority must be an integer')
        if (isinstance(weight, bool) or not isinstance(weight, (int, float))
                or not math.isfinite(weight) or weight <= 0):
            raise ValueError('weight must be a positive finite number')

    def _ordered_queue(self) -> list[_Request]:
        return sorted(
            self._queued.values(),
            key=lambda entry: (-entry.priority, -entry.weight, entry.sequence),
        )

    def _push(self, entry: _Request) -> None:
        heapq.heappush(
            self._heap,
            (-entry.priority, -entry.weight, entry.sequence, entry.request_id),
        )

    def _enqueue(self, entry: _Request) -> None:
        self._queued[entry.request_id] = entry
        self._push(entry)

    def _pop_next(self) -> _Request | None:
        while self._heap:
            neg_priority, neg_weight, sequence, request_id = heapq.heappop(self._heap)
            entry = self._queued.get(request_id)
            if (
                entry is not None
                and entry.sequence == sequence
                and neg_priority == -entry.priority
                and neg_weight == -entry.weight
            ):
                del self._queued[request_id]
                return entry
        return None

    def _promote_next(self) -> AdmissionResult | None:
        while len(self._active) < self.max_concurrent:
            entry = self._pop_next()
            if entry is None:
                return None
            return self._admit(entry, evicted=())
        return None

    def _admit(self, entry: _Request, *, evicted: tuple[str, ...]) -> AdmissionResult:
        restored, payload = self._take_snapshot(entry.request_id)
        if payload is not None:
            entry.snapshot = payload
        self._active[entry.request_id] = entry
        return AdmissionResult(
            entry.request_id,
            admitted=True,
            evicted=evicted,
            restored=restored,
            snapshot=payload,
        )

    def _pick_victim(self, priority: int, weight: float) -> _Request | None:
        # Only strictly lower-priority work may be displaced.  Idle slots are
        # preferred so running decode loops are not interrupted needlessly.
        candidates = [
            entry for entry in self._active.values()
            if (entry.priority, entry.weight) < (priority, weight)
        ]
        if not candidates:
            return None
        idle = [entry for entry in candidates if entry.idle]
        return min(idle or candidates, key=lambda entry: (
            entry.priority, entry.weight, entry.sequence))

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
