---
status: green
revised_at: "2026-12-23T12:23:27+00:00"
---

A visible dashboard can trigger its own refreshes. The storage CommitWatcher treats a writable file close (IN_CLOSE_WRITE) as dirty even without a commit. Dashboard snapshot reads use writable connections. The stream forwards dirty signals as state events. After 60 ms the visible client requests a fresh snapshot, bypassing the cache and repeating the work.

On halomit, 20 of 20 direct snapshot reads produced a watcher wake with unchanged SQLite data_version, versus 3 of 20 equal 30 ms control waits. A client following the refresh logic requested 36 snapshots in five seconds. Combined controller and scheduler demand reached 0.38 CPU-seconds per second versus 0.02 with only the stream connected. These measurements exclude browser rendering. Fan speed was unavailable.

Verify a fix by checking that reads alone settle, genuine commits still wake visible clients and activity updates still arrive. Compare fresh request counts and process CPU with the stream connected before and after enabling the refresh path.
