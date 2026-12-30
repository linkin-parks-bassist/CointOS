---
status: green
revised_at: "2026-12-30T14:40:40+00:00"
---

In current source, MainActivity.onStart gives new requests fresh OkHttp pools because a half-open HTTP/2 connection can survive a background network change. Existing calls keep their sockets. A paired challenge has a six-second deadline shared with the roster, overview or inbox snapshot for that request. Chat and rates must deliver their first parsed event within six seconds per attempt. Once live, chat expects an eight-second heartbeat within its 15-second idle timeout, whereas rates allows 27 seconds for a 15-second heartbeat. Both feeds reconnect after failure. ForegroundTest covers silent sockets and recovery beyond the opening deadline.

Android Hub shares one `ReconnectNotice` per server session. Transport loss or HTTP 408/502/503/504 starts a 20-second grace period. This covers a 15-second restart plus one capped stream retry. Repeated failures keep the first deadline. While the outage lasts, polling, streaming and sending contribute no separate error rows or diagnostic actions. After grace the only notice is “Connection down. Retrying…”. A successful request or live update clears it immediately, so late failures from that outage cannot bring it back. A rejected request or malformed response instead reports its specific problem. A lost send receipt retains the draft and operation ID for an unchanged retry; reconnecting never resends automatically. `ReconnectNoticeTest` checks timing while `OutageScreenTest` renders the shared notice with chat and root reviews.
