---
status: green
revised_at: "2026-12-05T10:32:04+00:00"
---

The OpenAI-compatible request transport in `cointos_scheduler/model.py` continues after an explicit HTTP 400 unsupported-image rejection by replacing image content parts with visible text errors and forwarding the sanitized request once. Recognized errors are `model does not support image input` and `image input requires a matching --mmproj`. Both user and tool image parts are covered; tool-call IDs, other content and later messages retain their ordering. The text tells the agent the image was omitted and forbids claiming to have inspected it.

Only the outgoing copy changes; retained native history is preserved. A later request containing the same image may require the same fallback. No fallback occurs after streaming has started, on unrelated errors, or recursively if the sanitized request is refused. If a refusal survives sanitization, `inference_health.category` classifies it as terminal `invalid_request`, so replaying the same retained history stops instead of looping. Supported images retain their normal path. This is capability degradation with an explicit agent-visible error, not successful visual inspection.

Evidence: `model.without_images`, `model.forward`, `inference_health.category`; `tests/scheduler/test_inference_recovery.py` covers continuation, tool pairing, original-body preservation and the one-attempt bound; `tests/scheduler/test_inference_health.py` covers the surviving-refusal terminal category. This contract concerns request-mode backends.
