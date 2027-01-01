---
status: green
revised_at: "2027-01-01T04:47:35+00:00"
---

Start Ctrl+Scroll Lock in an OpenCode or Gofer terminal. A left click that focuses another registered OpenCode or Gofer terminal redirects subsequent speech. This includes standalone sessions and the OpenCode TUIs for persistent identities and managed jobs. Check the overlay name. Same-session clicks, failed matches and other applications keep the recipient. Keyboard focus changes alone never trigger the check. Hold-to-talk, direct agent toggles and recordings started in Codex stay pinned.

The system input helper sends a nonblocking one-byte signal to `$XDG_RUNTIME_DIR/dictate/voice-click.sock` on a left press without coordinates or text. A focused OpenCode or Gofer toggle listens. The user daemon owns switching rules, so changing these rules does not require reinstalling the system helper. After 60 ms for compositor focus, `voice_focus.py --switching` probes the active terminal with switchable candidates, checks that it is still active and excludes Codex binding. The click is inferred from the active terminal after the press; it is not a window ID.

The capture thread buffers packets while resolving the click. A confirmed switch queues the old final segment, a recipient marker and subsequent audio in order. A new VAD boundary prevents pre-roll crossing into the next session. The worker drains the previous recipient’s pending words before updating the indicator and keeps the same recorder and stop key. An ignored click feeds buffered samples to the original decoder. `scripts/dictation/check-controls` simulates mode eligibility and audio separation.
