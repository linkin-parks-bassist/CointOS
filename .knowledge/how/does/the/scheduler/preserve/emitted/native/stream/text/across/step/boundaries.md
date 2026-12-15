---
status: green
revised_at: "2026-12-15T01:08:02+00:00"
---

`control_socket.step` live streaming must only emit prefixes of the final detokenized text. A native step boundary can split a multi-byte UTF-8 token sequence: an intermediate `call(config, 'text', tokens)` then ends in `U+FFFD`, while the next step's full detokenization of the completed sequence replaces it with the real character. Seeding the next live parse with a `decoded_text` ending in `U+FFFD` makes that replacement character mid-string, so `chat.read` emits it, and the final prefix check raises non-transient `RuntimeError('native decoding rewrote previously emitted output')`.

Commit `5ca7e331` skips live streaming for a step whose `base_text` ends with `U+FFFD` and freezes the live parser on decoder `UnicodeDecodeError`, a replacement character in a piece, or any source that no longer starts with the already emitted text. State text updates only after both sources validate, and the exact final delta is emitted from full detokenization. Regression: `tests/scheduler/test_chat_dialects.py::ChatDialectTests::test_control_socket_step_suspends_live_stream_at_split_utf8_boundary` reproduces the old failure and passes with the fix.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m pytest -q tests/scheduler/test_chat_dialects.py::ChatDialectTests::test_control_socket_step_suspends_live_stream_at_split_utf8_boundary
```
