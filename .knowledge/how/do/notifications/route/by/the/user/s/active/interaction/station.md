---
status: green
revised_at: "2027-01-02T14:50:48+00:00"
---

`cointos/interaction_station.py` is the sole authority. It stores one record in the existing SQLite `objects` table with `kind='interaction_station'`, `id='active'`: `{station, updated_at, reason, capabilities}`. `claim(root, station, reason='open', now=None)` validates the station string and reason (`open`, `focus`, `send`, `manual`) and writes it; `current(root)` reads it; `should_notify(root, station, *, is_alarm=False)` returns true for emergency alarms and before any station is claimed, otherwise only when the active station matches.

`hub_channel.ROUTES` includes `station`, so paired Android Hub and authorized loopback Desktop Hub can call `GET /dashboard/chat/station` (returns the current record or null) and `POST /dashboard/chat/station` with `{"station": id, "reason": reason}`. `GET /dashboard/chat/inbox?after=<seq>&since=<ms>&station=<id>` is available on both trusted routes; `chat.inbox` omits non-alarm messages when the supplied station is not active while the cursor still advances to the head so switching back never replays suppressed notifications. Alarms are always returned. `POST /dashboard/chat/messages` claims the station with reason `send` when `X-CointOS-Station` or the payload `station` field supplies a usable hint.

Android claims `android` with reason `open` in `MainActivity.onResume` and MessageJob polls with `station=android`. Desktop claims `desktop` with reason `focus` when the window opens or gains focus in `Main.kt`; `DesktopAlertMonitor` polls with `station=desktop` and sends GNOME notifications via `notify-send` titled `CointOS — <AgentName>`, suppressing notifications for the chat already focused on screen. Tests: `tests/cointos/test_interaction_station.py`, `tests/cointos/test_chat.py::test_paired_inbox_pages_only_incoming_chat`, and `DesktopPlatformTest.alertTrackerDispatchesBackgroundAndAlarmNotificationsWithoutDuplicates`.
