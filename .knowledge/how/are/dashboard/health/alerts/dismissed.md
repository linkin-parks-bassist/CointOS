---
status: green
revised_at: "2026-12-04T06:33:56+00:00"
---

The dashboard's attention panel lists each alert type from the last hour as its own row, with its count and the time of its latest event. An alert type is any event type containing one of the markers in `cointos/dashboard.py` `_ALERT_MARKERS`: fail, died, exhausted, unresponsive, wedge, stall, stuck, broken, storm, pressure, memory.high, refusal, expired, hanging, push_lag or error. Health probes are never alerts.

With dashboard control, each alert row has a Dismiss button, and "Dismiss all alerts" appears in the panel header when two or more alerts show. Dismissal sends `POST /dashboard/alerts/dismiss` with `{"types": [...], "until": <latest alert time>}`. It needs the same authorization as other dashboard controls: the admin token, or a dashboard session with a matching Origin. `dashboard.dismiss_alerts` stores one `dashboard_alert_acks` object per type in the CointOS state database, with `until` clamped to the moment of dismissal, and clears the snapshot cache. The snapshot then counts only that type's events after `until`. A newer alert of the same type therefore reappears with a count covering only events since the dismissal. The page also hides the dismissed rows at once, and restores them if the request fails. Read-only views show no dismiss controls.

Proof:

```bash
COINTOS_QUICK_LIMIT=1 .venv/bin/python -m pytest -q -p no:warnings \
  tests/cointos/test_dashboard.py::DashboardTests::test_dismissed_alert_types_hide_until_a_newer_alert_of_that_type \
  tests/cointos/test_dashboard_local_controls.py::LocalDashboardControls::test_alert_dismissal_needs_dashboard_control_and_a_matching_origin
```

The dashboard test covers validation, clamping, hiding and reappearance. The local-controls test covers authorization and origin checks for the route.
