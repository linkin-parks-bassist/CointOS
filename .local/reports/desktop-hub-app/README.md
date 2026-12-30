# CointOS Hub · standalone Linux desktop milestone

The prototype already had a real GTK4 application window, a tree of address buttons, a live server-sent event subscription, draft retention and uncertain-send retry. It needed a module invocation and showed the entire chat as one label. The shared plan is Android-first, so this milestone packages the existing Linux client and improves the conversation view without changing the service or browser client.

## Runnable now

Find **CointOS Hub** in Applications. `scripts/install-desktop-hub` installs or updates the user launcher, scalable icon and standalone `~/.local/bin/cointos-hub` copy. It uses `/usr/bin/python3` with PyGObject and GTK4. The checkout is not needed after installation. The existing loopback dashboard must be running at 127.0.0.1:4222 with chat access.

Overview opens first. Search by conversation name, address, state or supervisor. Persistent agents precede jobs. Select a row for a live timeline with selectable directional bubbles, explicit routes and times. Click Send or press Enter; Shift+Enter adds a line. An uncertain send retains the draft and reuses its operation ID for an unchanged retry. Acceptance does not confirm delivery.

## Checks on halomit

- `desktop-file-validate` passed on the installed entry. GIO resolved the desktop ID and GTK found its icon. The installed executable matched the source byte for byte. Two `gtk-launch org.cointos.Hub` activations under Xvfb on a private D-Bus session retained the same application bus owner. A minimal private bus avoided desktop portal/FUSE services unavailable in the sandbox. Xvfb used software rendering.
- A read-only Xvfb run against loopback populated 128 addresses plus Overview. Selecting an agent received an HTTP 200 event stream with a 100-message reset. GTK laid out 100 bubbles and followed the end. No live sends, message bodies or screenshots were used as evidence.
- Five tests passed with the command below. System Python supplies GTK while the project environment supplies the service dependencies needed by pytest fixtures. The synthetic GTK test exercises search, selection, archived warnings, drafts, literal multiline text, bubble direction, duplicate suppression, the rolling 100-message limit, unread jump, lost acknowledgement, identical retry, acceptance and removal. Only the fixture received test sends.

```sh
PYTHONPATH=$HOME/Projects/CointOS/.venv/lib/python3.12/site-packages \
GTK_A11Y=none GDK_BACKEND=x11 GSK_RENDERER=cairo HUB_TEST_XVFB=1 \
xvfb-run -a /usr/bin/python3 -m pytest -q tests/cointos/test_hub.py tests/cointos/test_desktop_hub.py
```

## Remaining

Only the selected conversation streams. Overview is a snapshot. No history paging, background notifications, cross-conversation unread totals, persistent drafts, native attachment handling or login flow yet. Open web chat for files. Desktop appearance, actual shell grouping and end-to-end delivery remain unverified. No desktop inspection, controller restart or OTA publication was performed.

## Test log — 2026-12-30 UTC

At 11:53 UTC on `526f768c`, the recorded command ran both Hub test files and all five tests passed in 1.41 s. The command exited 1 because the repository's quick-suite duration guard flagged `tests/cointos/test_desktop_hub.py::test_native_conversations` at 0.8 s, above the default 0.1 s `COINTOS_QUICK_LIMIT`, and that test has no `slow` marker. The [complete output](tests.log) and [command and environment](command-env.txt) are retained here. No product code changed; the nonzero exit status comes from the unmarked test duration rather than an assertion failure.
