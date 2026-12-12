"""Sparse in-memory async event router for targeted, zero-polling wakeups.

SQLite remains the durable append-only event log and delivery receipt store.
EventRouter handles live wakeups in O(1) by stream and direct-message recipient
so publishing an event wakes only matching subscribers rather than broadcasting
to every waiter or polling the database.
"""
import asyncio
import contextlib


class EventRouter:
    """In-memory sparse pub/sub wakeup router."""

    def __init__(self):
        self._gen = 0
        self._stream_waiters: dict[str, set[asyncio.Event]] = {}
        self._recipient_waiters: dict[str, set[asyncio.Event]] = {}
        self._wildcard_waiters: set[asyncio.Event] = set()
        self._delivery_waiters: set[asyncio.Event] = set()

    @property
    def generation(self) -> int:
        return self._gen

    def notify(self, event=None, *, deliveries_created: bool = True) -> None:
        """Wake only the waiters interested in `event` (or all waiters when `event is None`)."""
        self._gen += 1
        if event is None:
            for w in list(self._wildcard_waiters):
                w.set()
            for w in list(self._delivery_waiters):
                w.set()
            for bucket in list(self._stream_waiters.values()):
                for w in list(bucket):
                    w.set()
            for bucket in list(self._recipient_waiters.values()):
                for w in list(bucket):
                    w.set()
            return

        if deliveries_created:
            for w in list(self._delivery_waiters):
                w.set()
        for w in list(self._wildcard_waiters):
            w.set()

        if not isinstance(event, dict):
            return
        stream = event.get('stream')
        payload = event.get('payload')
        if stream == 'agent.messages' and isinstance(payload, dict):
            recipient = payload.get('to')
            if isinstance(recipient, str) and recipient:
                for w in list(self._recipient_waiters.get(recipient, ())):
                    w.set()
        if isinstance(stream, str) and stream:
            for w in list(self._stream_waiters.get(stream, ())):
                w.set()

    @contextlib.contextmanager
    def subscribe(self, *, streams=(), recipients=(), wildcard: bool = False, deliveries: bool = False):
        """Register a targeted asyncio.Event waiter and remove it automatically on exit."""
        waiter = asyncio.Event()
        stream_keys = [s for s in streams if isinstance(s, str) and s]
        recipient_keys = [r for r in recipients if isinstance(r, str) and r]
        if wildcard:
            self._wildcard_waiters.add(waiter)
        if deliveries:
            self._delivery_waiters.add(waiter)
        for s in stream_keys:
            self._stream_waiters.setdefault(s, set()).add(waiter)
        for r in recipient_keys:
            self._recipient_waiters.setdefault(r, set()).add(waiter)
        try:
            yield waiter
        finally:
            if wildcard:
                self._wildcard_waiters.discard(waiter)
            if deliveries:
                self._delivery_waiters.discard(waiter)
            for s in stream_keys:
                bucket = self._stream_waiters.get(s)
                if bucket is not None:
                    bucket.discard(waiter)
                    if not bucket:
                        self._stream_waiters.pop(s, None)
            for r in recipient_keys:
                bucket = self._recipient_waiters.get(r)
                if bucket is not None:
                    bucket.discard(waiter)
                    if not bucket:
                        self._recipient_waiters.pop(r, None)

    async def wait(self, waiter: asyncio.Event, timeout: float = 15.0) -> bool:
        """Await a registered waiter with a bounded keepalive timeout. Returns True if signalled."""
        try:
            await asyncio.wait_for(waiter.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def stats(self) -> dict[str, int]:
        return {
            'generation': self._gen,
            'stream_buckets': len(self._stream_waiters),
            'recipient_buckets': len(self._recipient_waiters),
            'wildcard_waiters': len(self._wildcard_waiters),
            'delivery_waiters': len(self._delivery_waiters),
        }
