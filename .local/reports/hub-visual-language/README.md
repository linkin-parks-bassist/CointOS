# Dashboard chat visual language

Source: `~/Projects/Website/style.css` at `af3c1f5`. The chat uses the website’s exact `ui-sans-serif, system-ui, sans-serif` stack. Because the browser resolves it locally, chat needs neither a font download nor a change to the dashboard CSP.

| Website token | Value | Chat use |
| --- | --- | --- |
| bg / glow | `#fff9f5` / `#ffd8d8` | Canvas with a 640px radial highlight at 88% 0%, fading to transparent at 70% |
| paper | `#fffdfb` | Roster, incoming messages, header and composer |
| ink / ink-soft / ink-faint | `#28262b` / `#5d565b` / `#766d71` | Body, status and secondary timestamps respectively |
| accent / accent-bright | `#9f3b52` / `#c23b56` | Links, focus, Send and selected initial; brighter hover and selection rule |
| accent-wash / row hover | `#f9eae6` / `#fff0ed` | Selection and navigation controls / hovered roster rows |
| line / shadow | `#9a858a` / `#e9d9d6` | 1px card outlines and hard 4px offset shadows |
| dark / dark-text | `#29272c` / `#fff5ef` | Outgoing messages and initials; dark 2px header and composer rules |
| transcript shadow / prompt / supporting text | `#e8b7b8` / `#ffb1b5` / `#e6d9d3` | Outgoing shadow and timestamp / attachment links / quoted preview |

## Type and rhythm

The site pairs 14px/1.45 card copy and 16px/1.55 prose (400) with 22px card titles (700, −.04em) and 30–45px section headings (−.055em). Chat uses 16px/1.5 messages, 13px metadata, 14px status, 22px conversation titles and a 30px roster title. The site’s 11–12px uppercase labels use 800–900 weight with .08–.19em tracking. Chat keeps the phase in its original case at 12px/800 with .08em tracking. Actions use 800. Links have .18em underline offset, while navigation underlines on hover at .35em. Keyboard focus gets a 2px accent outline with 4px offset.

Site cards have square corners, 14px gaps and 21px padding. Panels use 11px × 16px insets. Chat takes the denser panel rhythm with 12px × 16px message padding and 18px between boxes, leaving 14px beyond the shadow. The 5px selection stripe comes from the site’s note boxes.

## Deliberate exceptions

The 52–84px hero, 58px section gaps and three-column grid would crowd the conversation. Chat keeps its 760px reading column, mobile navigation, touch targets and inline timestamps. The site’s `ui-monospace, SFMono-Regular, Menlo, monospace` is for code and terminal transcripts, not conversational messages. Outgoing cards reduce the transcript’s 7px shadow to 4px. Only status dots and floating media controls stay circular. Running green `#4d8152` and refresh amber `#994611` / `#d57716` retain operational meaning. This change covers the page, not launcher artwork, the install manifest or native clients.

## Verification

Chromium rendered the same synthetic conversation at 1280×844 ([before](before-1280.png), [after](after-1280.png)) and 390×844 ([before](before-390.png), [after](after-390.png)). [Capture script](capture.cjs) checks horizontal fit and measures the sender/time against the last text line: 3px below its top inline, 27px when wrapped. The markup and script following the stylesheet are byte-identical to `4cb8be23`, which includes `49d11fa8`.

[Test log](test.log): 69 passed, including four Chromium cases, plus 8 subtests and 39 warnings. With Node 24, Playwright 1.65.1 on `NODE_PATH`, `CHROMIUM_PATH` pointing to Chromium headless shell 1252 and the project virtual environment active:

```sh
python -m pytest -v -m '' tests/cointos/chat_browser.py tests/cointos/test_chat*.py tests/cointos/test_dashboard*.py tests/cointos/test_hub_channel.py
node .local/reports/hub-visual-language/capture.cjs
```

After copying only `cointos/chat.html` into the editable controller checkout, `cmp` confirmed that `GET http://127.0.0.1:4222/dashboard/chat` matched the tested file byte for byte (SHA-256 `62449f7d8e99f3ccd528cb0f53845e3437a42725282ed79408d2e17d5665f8d3`). Reload the page to pick up the stylesheet.
