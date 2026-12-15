"""Regression tests for shared chat reader/dialect support (Halogen/Qwen3.8 and Qwen4 bare tags)."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from cointos_scheduler import chat, control_socket


def _qwen4_tokenize(text: str) -> list[int]:
    """Model-specific tokenizer where bare '<think' and '</think' are single special tokens."""
    tokens = []
    i = 0
    specials = {"<think": 151667, "</think": 151668, "\n": 198, ">": 29}
    while i < len(text):
        matched = False
        for tok, tid in specials.items():
            if text.startswith(tok, i):
                tokens.append(tid)
                i += len(tok)
                matched = True
                break
        if not matched:
            tokens.append(1000 + ord(text[i]))
            i += 1
    return tokens


def _qwen38_tokenize(text: str) -> list[int]:
    """Legacy Halogen/Qwen3.8 tokenizer where '<think>' and '</think>' are single special tokens."""
    tokens = []
    i = 0
    specials = {"<think>": 151667, "</think>": 151668, "\n": 198}
    while i < len(text):
        matched = False
        for tok, tid in specials.items():
            if text.startswith(tok, i):
                tokens.append(tid)
                i += len(tok)
                matched = True
                break
        if not matched:
            tokens.append(1000 + ord(text[i]))
            i += 1
    return tokens


class ChatDialectTests(unittest.TestCase):
    def test_qwen38_legacy_angle_bracket_dialect_preserved(self):
        prompt = "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n<think>\n"
        r = chat.reader({"reasoning_budget": 100}, prompt, _qwen38_tokenize)
        self.assertTrue(r["thinking"])
        self.assertEqual(r["think_close_marker"], "</think>")
        self.assertEqual(r["think_end"], 151668)
        self.assertEqual(r["think_close_text"], "\n</think>\n\n")
        self.assertEqual(r["think_close"], _qwen38_tokenize("\n</think>\n\n"))

        p1 = chat.read(r, "plan</thi", final=False)
        self.assertEqual((p1["reasoning"], p1["content"], p1["phase"]), ("plan", "", "reasoning"))
        p2 = chat.read(r, "plan</think>\n\nanswer", final=True)
        self.assertEqual((p2["reasoning"], p2["content"], p2["phase"]), ("plan", "answer", "writing"))

    def test_qwen4_bare_dialect_split_close_optional_angle_and_markdown_quote(self):
        prompt = "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n<think"
        r = chat.reader({"reasoning_budget": 64}, prompt, _qwen4_tokenize)
        self.assertTrue(r["thinking"])
        self.assertEqual(r["think_close_marker"], "</think")
        self.assertEqual(r["think_end"], 151668)
        self.assertEqual(r["think_close_text"], "\n</think\n\n")
        self.assertEqual(r["think_close"], _qwen4_tokenize("\n</think\n\n"))

        # Split marker withheld while reasoning.
        s1 = chat.read(r, "step 1</thi", final=False)
        self.assertEqual((s1["reasoning"], s1["content"], s1["phase"]), ("step 1", "", "reasoning"))
        # Bare close with no angle yet -> content empty, phase writing.
        s2 = chat.read(r, "step 1</think", final=False)
        self.assertEqual((s2["reasoning"], s2["content"], s2["phase"]), ("step 1", "", "writing"))
        # Optional trailing '>' consumed, while later Markdown blockquote '>' is preserved.
        s3 = chat.read(r, "step 1</think>\n> quoted line", final=True)
        self.assertEqual((s3["reasoning"], s3["content"], s3["phase"]), ("step 1", "> quoted line", "writing"))
        # Without optional trailing '>', Markdown blockquote '>' after newline is NOT stripped.
        s4 = chat.read(r, "step 1</think\n> quoted line", final=True)
        self.assertEqual((s4["reasoning"], s4["content"], s4["phase"]), ("step 1", "> quoted line", "writing"))

    def test_reasoning_off_and_resumed_assistant_for_both_dialects(self):
        # Reasoning off (bare Qwen4 and legacy Qwen3.8).
        off_q4 = chat.reader({}, "<|im_start|>assistant\n<think</think", _qwen4_tokenize)
        self.assertFalse(off_q4["thinking"])
        off_q38 = chat.reader({}, "<|im_start|>assistant\n<think>\n\n</think>\n\n", _qwen38_tokenize)
        self.assertFalse(off_q38["thinking"])

        # Resumed assistant mid-reasoning computes reasoning_used accurately.
        resumed_q4 = chat.reader(
            {"reasoning_budget": 50},
            "<|im_start|>assistant\n<thinkalready",
            _qwen4_tokenize,
        )
        self.assertTrue(resumed_q4["thinking"])
        self.assertEqual(resumed_q4["reasoning_used"], len("already"))

    def test_typed_xml_tools_ignored_inside_reasoning_and_parsed_outside(self):
        tools = [{
            "type": "function",
            "function": {
                "name": "ping",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "flag": {"type": "boolean"},
                        "count": {"type": "integer"},
                        "label": {"type": "string"},
                    },
                },
            },
        }]
        r = chat.reader({"tools": tools}, "<|im_start|>assistant\n<think", _qwen4_tokenize)
        # Tool call XML inside reasoning stays reasoning text and emits no tool_calls.
        inside = (
            "considering <tool_call>\n<function=ping>\n<parameter=flag>\ntrue\n</parameter>\n"
            "</function>\n</tool_call> first</think>\nfinal text"
        )
        p_in = chat.read(r, inside, final=True)
        self.assertEqual(p_in["tool_calls"], [])
        self.assertIn("<tool_call>", p_in["reasoning"])
        self.assertEqual(p_in["content"], "final text")

        # Tool call XML outside reasoning parses typed parameters.
        outside = (
            "done thinking</think>\nCalling tool\n<tool_call>\n<function=ping>\n"
            "<parameter=flag>\nTrue\n</parameter>\n<parameter=count>\n3\n</parameter>\n"
            "<parameter=label>\n123\n</parameter>\n</function>\n</tool_call>"
        )
        p_out = chat.read(r, outside, final=True)
        self.assertEqual(p_out["reasoning"], "done thinking")
        self.assertEqual(p_out["content"], "Calling tool")
        self.assertEqual(len(p_out["tool_calls"]), 1)
        args = json.loads(p_out["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(args, {"flag": True, "count": 3, "label": "123"})

    def test_reasoning_budget_rejects_tokenizer_without_single_close_token(self):
        with self.assertRaises(ValueError):
            chat.reader(
                {"reasoning_budget": 16},
                "<|im_start|>assistant\n<think",
                lambda s: [1, 2],  # never a single token
            )

    def test_control_socket_step_streams_qwen4_bare_dialect_monotonically(self):
        prompt = "<|im_start|>user\nping<|im_end|>\n<|im_start|>assistant\n<think"
        prompt_tokens = _qwen4_tokenize(prompt)
        stream_pieces = [
            "think ",
            "hard</thi",
            "nk",
            ">\n> quote\n<tool_call>\n<function=ping>\n<parameter=flag>\ntrue\n</parameter>\n</function>\n</tool_call>",
        ]
        piece_tokens = {i + 1: piece for i, piece in enumerate(stream_pieces)}
        held_tokens: list[int] = []
        step_idx = 0

        def fake_call(_cfg, action, **kwargs):
            nonlocal held_tokens, step_idx
            if action == "info":
                return {"identity": "qwen4-fixture", "resident_switch": True, "owners": []}
            if action == "render":
                return {"prompt": prompt, "tokens": list(prompt_tokens)}
            if action == "tokenize":
                return {"tokens": _qwen4_tokenize(kwargs["text"])}
            if action == "select":
                return {"tokens": list(held_tokens)}
            if action == "release_residents":
                held_tokens = []
                return {}
            if action == "prefill":
                held_tokens = list(kwargs["tokens"])
                return {"prefill_seconds": 0.01, "prefill_tokens": len(held_tokens)}
            if action == "think":
                step_idx += 1
                tok = step_idx
                held_tokens.append(tok)
                return {
                    "tokens": [tok],
                    "held": len(held_tokens),
                    "done": step_idx == len(stream_pieces),
                    "generation_seconds": 0.01,
                }
            if action == "text":
                return {"content": "".join(piece_tokens[t] for t in kwargs["tokens"])}
            raise AssertionError(f"unexpected action {action}")

        tools = [{
            "type": "function",
            "function": {
                "name": "ping",
                "parameters": {"type": "object", "properties": {"flag": {"type": "boolean"}}},
            },
        }]
        body = {"messages": [{"role": "user", "content": "ping"}], "tools": tools, "stream": True}
        cfg = {"namespace": "fixture", "model": "Qwen4-35B-A3B-Q4_K_M", "chunk_tokens": 4, "snapshots": False}
        state = None
        reasoning_deltas = []
        content_deltas = []
        tool_calls = []

        with patch.object(control_socket, "call", side_effect=fake_call):
            for _ in range(10):
                res = control_socket.step(cfg, "owner1", body, state)
                state = res["state"]
                for raw in res["chunks"]:
                    payload = raw.strip()
                    if payload.startswith("data: "):
                        payload = payload[6:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    chunk = json.loads(payload)
                    delta = chunk["choices"][0]["delta"]
                    if delta.get("reasoning_content"):
                        reasoning_deltas.append(delta["reasoning_content"])
                    if delta.get("content"):
                        content_deltas.append(delta["content"])
                    if delta.get("tool_calls"):
                        tool_calls.extend(delta["tool_calls"])
                if res["done"]:
                    break

        self.assertEqual("".join(reasoning_deltas), "think hard")
        self.assertEqual("".join(content_deltas), "> quote")
        self.assertEqual(len(tool_calls), 1)
        self.assertEqual(json.loads(tool_calls[0]["function"]["arguments"]), {"flag": True})

    def test_control_socket_step_keeps_content_monotonic_when_tool_call_follows_newlines(self):
        prompt = "<|im_start|>user\nping<|im_end|>\n<|im_start|>assistant\n"
        prompt_tokens = _qwen38_tokenize(prompt)
        pieces = [
            "Checking",
            "\n",
            "\n",
            "<tool_call>\n<function=ping>\n<parameter=flag>\ntrue\n</parameter>\n</function>\n</tool_call>",
        ]
        piece_bytes = {i + 1: piece.encode() for i, piece in enumerate(pieces)}
        held_tokens: list[int] = []
        cursor = 0

        def fake_call(_cfg, action, **kwargs):
            nonlocal cursor
            if action == "info":
                return {"identity": "fixture", "resident_switch": True, "owners": []}
            if action == "render":
                return {"prompt": prompt, "tokens": list(prompt_tokens)}
            if action == "tokenize":
                return {"tokens": _qwen38_tokenize(kwargs["text"])}
            if action == "select":
                return {"tokens": list(held_tokens)}
            if action == "release_residents":
                held_tokens.clear()
                return {}
            if action == "prefill":
                held_tokens[:] = list(kwargs["tokens"])
                return {"prefill_seconds": 0.01, "prefill_tokens": len(held_tokens)}
            if action == "think":
                tok = cursor + 1
                cursor += 1
                held_tokens.append(tok)
                if kwargs.get("on_frame"):
                    kwargs["on_frame"]([tok], piece_bytes[tok])
                return {"tokens": [tok], "held": len(held_tokens),
                        "done": cursor == len(pieces), "generation_seconds": 0.01}
            if action == "text":
                return {"content": b"".join(piece_bytes[t] for t in kwargs["tokens"]).decode()}
            raise AssertionError(f"unexpected action {action}")

        tools = [{
            "type": "function",
            "function": {
                "name": "ping",
                "parameters": {"type": "object", "properties": {"flag": {"type": "boolean"}}},
            },
        }]
        body = {"messages": [{"role": "user", "content": "ping"}], "tools": tools, "stream": True}
        cfg = {"namespace": "fixture", "model": "fixture", "chunk_tokens": 4, "snapshots": False}
        state = None
        frames = []
        content_deltas = []
        tool_calls = []

        with patch.object(control_socket, "call", side_effect=fake_call):
            for _ in range(len(pieces) + 3):
                result = control_socket.step(cfg, "owner", body, state, on_chunk=frames.append)
                state = json.loads(json.dumps(result["state"]))
                for raw in [*frames, *result["chunks"]]:
                    payload = raw.strip()
                    if payload.startswith("data: "):
                        payload = payload[6:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    delta = json.loads(payload)["choices"][0]["delta"]
                    if delta.get("content"):
                        content_deltas.append(delta["content"])
                    if delta.get("tool_calls"):
                        tool_calls.extend(delta["tool_calls"])
                frames.clear()
                if result["done"]:
                    break

        self.assertEqual("".join(content_deltas), "Checking")
        self.assertEqual(len(tool_calls), 1)
        self.assertEqual(json.loads(tool_calls[0]["function"]["arguments"]), {"flag": True})

    def test_control_socket_step_emits_final_trailing_newlines_without_tool_call(self):
        prompt = "<|im_start|>user\nping<|im_end|>\n<|im_start|>assistant\n"
        prompt_tokens = _qwen38_tokenize(prompt)
        pieces = ["Checking", "\n", "\n"]
        piece_bytes = {i + 1: piece.encode() for i, piece in enumerate(pieces)}
        held_tokens: list[int] = []
        cursor = 0

        def fake_call(_cfg, action, **kwargs):
            nonlocal cursor
            if action == "info":
                return {"identity": "fixture", "resident_switch": True, "owners": []}
            if action == "render":
                return {"prompt": prompt, "tokens": list(prompt_tokens)}
            if action == "tokenize":
                return {"tokens": _qwen38_tokenize(kwargs["text"])}
            if action == "select":
                return {"tokens": list(held_tokens)}
            if action == "release_residents":
                held_tokens.clear()
                return {}
            if action == "prefill":
                held_tokens[:] = list(kwargs["tokens"])
                return {"prefill_seconds": 0.01, "prefill_tokens": len(held_tokens)}
            if action == "think":
                tok = cursor + 1
                cursor += 1
                held_tokens.append(tok)
                if kwargs.get("on_frame"):
                    kwargs["on_frame"]([tok], piece_bytes[tok])
                return {"tokens": [tok], "held": len(held_tokens),
                        "done": cursor == len(pieces), "generation_seconds": 0.01}
            if action == "text":
                return {"content": b"".join(piece_bytes[t] for t in kwargs["tokens"]).decode()}
            raise AssertionError(f"unexpected action {action}")

        body = {"messages": [{"role": "user", "content": "ping"}], "stream": True}
        cfg = {"namespace": "fixture", "model": "fixture", "chunk_tokens": 4, "snapshots": False}
        state = None
        frames = []
        content_deltas = []

        with patch.object(control_socket, "call", side_effect=fake_call):
            for _ in range(len(pieces) + 3):
                result = control_socket.step(cfg, "owner", body, state, on_chunk=frames.append)
                state = json.loads(json.dumps(result["state"]))
                for raw in [*frames, *result["chunks"]]:
                    payload = raw.strip()
                    if payload.startswith("data: "):
                        payload = payload[6:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    delta = json.loads(payload)["choices"][0]["delta"]
                    if delta.get("content"):
                        content_deltas.append(delta["content"])
                frames.clear()
                if result["done"]:
                    break

        self.assertEqual("".join(content_deltas), "Checking\n\n")

    def test_control_socket_step_suspends_live_stream_at_split_utf8_boundary(self):
        prompt = "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n"
        prompt_tokens = _qwen38_tokenize(prompt)
        tokens = [1, 2, 3, 4]
        pieces = {1: b"hello ", 2: b" \xe2\x8a", 3: b"\x87", 4: b" world"}
        held_tokens: list[int] = []
        cursor = 0

        def detokenize(ids):
            # Intermediate detokenization of an incomplete trailing UTF-8 sequence
            # emits U+FFFD; the completed sequence decodes to its real character.
            return b"".join(pieces[t] for t in ids).decode("utf-8", "replace")

        def fake_call(_cfg, action, **kwargs):
            nonlocal cursor
            if action == "info":
                return {"identity": "fixture", "resident_switch": True, "owners": []}
            if action == "render":
                return {"prompt": prompt, "tokens": list(prompt_tokens)}
            if action == "tokenize":
                return {"tokens": _qwen38_tokenize(kwargs["text"])}
            if action == "select":
                return {"tokens": list(held_tokens)}
            if action == "release_residents":
                held_tokens.clear()
                return {}
            if action == "prefill":
                held_tokens[:] = list(kwargs["tokens"])
                return {"prefill_seconds": 0.01, "prefill_tokens": len(held_tokens)}
            if action == "think":
                new = tokens[cursor: cursor + kwargs["max_new"]]
                cursor += len(new)
                held_tokens.extend(new)
                if kwargs.get("on_frame"):
                    for token in new:
                        kwargs["on_frame"]([token], pieces[token])
                return {"tokens": new, "held": len(held_tokens),
                        "done": cursor == len(tokens), "generation_seconds": 0.01}
            if action == "text":
                return {"content": detokenize(kwargs["tokens"])}
            raise AssertionError(f"unexpected action {action}")

        cfg = {"namespace": "fixture", "model": "generated", "chunk_tokens": 2, "snapshots": False}
        body = {"messages": [{"role": "user", "content": "hi"}], "stream": True}
        state = None
        frames = []
        content_deltas = []

        with patch.object(control_socket, "call", side_effect=fake_call):
            for _ in range(5):
                result = control_socket.step(cfg, "owner", body, state, on_chunk=frames.append)
                state = json.loads(json.dumps(result["state"]))
                for raw in [*frames, *result["chunks"]]:
                    payload = raw.strip()
                    if payload.startswith("data: "):
                        payload = payload[6:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    delta = json.loads(payload)["choices"][0]["delta"]
                    if delta.get("content"):
                        content_deltas.append(delta["content"])
                frames.clear()
                if result["done"]:
                    break

        self.assertTrue(result["done"])
        self.assertEqual("".join(content_deltas), "hello  ⊇ world")
        self.assertNotIn("\ufffd", "".join(content_deltas))

    def test_native_http_tokenize_sends_allow_special_only_for_markers_never_bos_or_data(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading
        from cointos_scheduler import native_http

        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                received.append((self.path, body))
                text = body["content"]
                allow_special = body.get("allow_special", body.get("add_special", False))
                if allow_special:
                    tokens = _qwen4_tokenize(text)
                else:
                    # Without allow_special, '</think' is ordinary multi-piece data, never a special ID.
                    tokens = [2000 + ord(ch) for ch in text]
                raw = json.dumps({"tokens": tokens}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            cfg = {"url": f"http://127.0.0.1:{port}"}
            def http_tokenize(text, *, allow_special=False):
                return native_http.call(
                    cfg, "tokenize", text=text,
                    **({"allow_special": True} if allow_special else {}),
                )["tokens"]

            # Ordinary data call omits allow_special and keeps add_special=False.
            data_tokens = http_tokenize("</think")
            self.assertGreater(len(data_tokens), 1)

            # Budget reader over real HTTP transport requests allow_special=True for markers
            # (with add_special=False so no BOS/EOS) and allow_special=False for resumed data.
            r = chat.reader(
                {"reasoning_budget": 32},
                "<|im_start|>assistant\n<thinkpartial",
                http_tokenize,
            )
            self.assertTrue(r["thinking"])
            self.assertEqual(r["think_end"], 151668)
            self.assertEqual(r["think_close"], _qwen4_tokenize("\n</think\n\n"))
            self.assertEqual(r["reasoning_used"], len("partial"))
        finally:
            server.shutdown()
            server.server_close()

        # Verify exact wire payloads: add_special is ALWAYS False; allow_special=True ONLY on markers.
        self.assertEqual(received, [
            ("/tokenize", {"content": "</think", "add_special": False}),
            ("/tokenize", {"content": "</think", "add_special": False, "allow_special": True}),
            ("/tokenize", {"content": "\n</think\n\n", "add_special": False, "allow_special": True}),
            ("/tokenize", {"content": "partial", "add_special": False}),
        ])

    def test_real_qwen4_text_codec_when_available(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading
        from cointos_scheduler import native_http

        serve_dir = Path("/home/david/Projects/qwen4-moe-dispatch/serve")
        gguf = Path("/home/david/.cache/cointos-speed/models/Qwen4-35B-A3B-Q4_K_M.gguf")
        if not (serve_dir.is_dir() and gguf.is_file()):
            self.skipTest("qwen4serve or GGUF not present")
        try:
            import tiktoken  # noqa: F401
        except ImportError:
            self.skipTest("tiktoken not installed in this venv")
        sys.path.insert(0, str(serve_dir))
        from qwen4serve.text import TextCodec
        codec = TextCodec(gguf)
        rendered = codec.render(messages=[{"role": "user", "content": "hi"}])
        prompt = rendered["prompt"] if isinstance(rendered, dict) else rendered

        # Verify ordinary data tokenization keeps '</think>' as multi-piece data,
        # while allow_special=True resolves its single protocol special token.
        self.assertTrue(prompt.endswith("<|im_start|>assistant\n<think>"))
        self.assertGreater(len(codec.tokenize_text("</think>", allow_special=False)), 1)
        special_ids = codec.tokenize_text("</think>", allow_special=True)
        self.assertEqual(len(special_ids), 1)

        class RealCodecHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                allow_special = body.get("add_special", body.get("allow_special", False))
                tokens = codec.tokenize_text(body["content"], allow_special=allow_special)
                raw = json.dumps({"tokens": tokens}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = HTTPServer(("127.0.0.1", 0), RealCodecHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            cfg = {"model": "Qwen4-35B-A3B-Q4_K_M", "url": f"http://127.0.0.1:{port}"}
            def http_tokenize(text, *, allow_special=False):
                return native_http.call(
                    cfg, "tokenize", text=text,
                    **({"allow_special": True} if allow_special else {}),
                )["tokens"]
            r = chat.reader({"reasoning_budget": 32}, prompt, http_tokenize)
            self.assertTrue(r["thinking"])
            self.assertEqual(r["think_close_marker"], "</think>")
            self.assertEqual(r["think_end"], special_ids[0])
            self.assertEqual(r["think_close"], codec.tokenize_text("\n</think>\n\n", allow_special=True))
        finally:
            server.shutdown()
            server.server_close()

    def test_control_socket_optional_sampling_fallback_emits_visible_receipt_and_preserves_kv(self):
        control_socket._UNSUPPORTED_SAMPLING.clear()
        prompt = "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n<think>"
        prompt_tokens = _qwen38_tokenize(prompt)
        held_tokens: list[int] = []
        think_samplings = []
        releases = []

        def fake_call(_cfg, action, **kwargs):
            nonlocal held_tokens
            if action == "info":
                return {"identity": "qwen4-nopenalty-v1", "resident_switch": True, "owners": []}
            if action == "render":
                return {"prompt": prompt, "tokens": list(prompt_tokens)}
            if action == "tokenize":
                return {"tokens": _qwen38_tokenize(kwargs["text"])}
            if action == "select":
                return {"tokens": list(held_tokens)}
            if action == "release_residents":
                releases.append(kwargs.get("owners"))
                held_tokens = []
                return {}
            if action == "prefill":
                held_tokens = list(kwargs["tokens"])
                return {"prefill_seconds": 0.01, "prefill_tokens": len(held_tokens)}
            if action == "think":
                samp = dict(kwargs.get("sampling") or {})
                think_samplings.append(samp)
                if samp.get("presence_penalty", 0.0) != 0.0:
                    raise RuntimeError("HTTP 400: presence_penalty must be 0.0 on this backend")
                if "min_p" in samp:
                    raise RuntimeError("HTTP 400: unsupported sampling option min_p")
                held_tokens.append(1)
                return {"tokens": [1], "held": len(held_tokens), "done": True, "generation_seconds": 0.01}
            if action == "text":
                return {"content": "</think>\nhello"}
            raise AssertionError(f"unexpected action {action}")

        body = {
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
            "temperature": 0.6,
            "presence_penalty": 0.5,
            "min_p": 0.05,
        }
        cfg = {"namespace": "fixture", "model": "Qwen4", "chunk_tokens": 4, "snapshots": False}
        with patch.object(control_socket, "call", side_effect=fake_call):
            s1 = control_socket.step(cfg, "owner1", body, None)
            self.assertFalse(s1["done"])
            s2 = control_socket.step(cfg, "owner1", body, s1["state"])
            self.assertTrue(s2["done"])
            self.assertEqual(releases, [])
            self.assertEqual(len(think_samplings), 3)
            self.assertEqual(think_samplings[0]["presence_penalty"], 0.5)
            self.assertEqual(think_samplings[1]["presence_penalty"], 0.0)
            self.assertIn("min_p", think_samplings[1])
            self.assertEqual(think_samplings[2]["presence_penalty"], 0.0)
            self.assertNotIn("min_p", think_samplings[2])
            self.assertEqual(think_samplings[2]["temperature"], 0.6)
            adj_by_key = {a["setting"]: a for a in s2["adjustments"]}
            self.assertEqual(adj_by_key["presence_penalty"]["requested"], 0.5)
            self.assertEqual(adj_by_key["presence_penalty"]["applied"], 0.0)
            self.assertEqual(adj_by_key["min_p"]["requested"], 0.05)
            self.assertIsNone(adj_by_key["min_p"]["applied"])

            think_samplings.clear()
            s3 = control_socket.step(cfg, "owner1", body, None)
            s4 = control_socket.step(cfg, "owner1", body, s3["state"])
            self.assertTrue(s4["done"])
            self.assertEqual(len(think_samplings), 1)
            self.assertEqual(think_samplings[0]["presence_penalty"], 0.0)
            self.assertNotIn("min_p", think_samplings[0])
            self.assertEqual({a["setting"] for a in s4["adjustments"]}, {"presence_penalty", "min_p"})

    def test_control_socket_unrelated_error_is_never_swallowed_by_optional_fallback(self):
        control_socket._UNSUPPORTED_SAMPLING.clear()
        prompt = "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n<think>"
        prompt_tokens = _qwen38_tokenize(prompt)
        held_tokens = list(prompt_tokens)

        def fake_call(_cfg, action, **kwargs):
            if action == "info":
                return {"identity": "qwen4-err-v1", "resident_switch": True, "owners": []}
            if action == "render":
                return {"prompt": prompt, "tokens": list(prompt_tokens)}
            if action == "select":
                return {"tokens": list(held_tokens)}
            if action == "think":
                raise RuntimeError("HTTP 500: GPU device lost")
            raise AssertionError(f"unexpected action {action}")

        body = {"messages": [{"role": "user", "content": "hi"}], "stream": True, "presence_penalty": 0.5}
        cfg = {"namespace": "fixture", "model": "Qwen4", "chunk_tokens": 4, "snapshots": False}
        with patch.object(control_socket, "call", side_effect=fake_call):
            with self.assertRaises(RuntimeError) as ctx:
                control_socket.step(cfg, "owner1", body, None)
        self.assertIn("GPU device lost", str(ctx.exception))

    def test_control_socket_completes_with_unusable_optional_settings(self):
        # Defaults-first: usable optional settings override, unusable ones warn + retain defaults
        # and the completion succeeds cleanly without raising.
        control_socket._UNSUPPORTED_SAMPLING.clear()
        prompt = "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n<think>"
        prompt_tokens = _qwen38_tokenize(prompt)
        held_tokens: list[int] = []
        seen_sampling = []

        def fake_call(_cfg, action, **kwargs):
            nonlocal held_tokens
            if action == "info":
                return {"identity": "qwen4-norm-v1", "resident_switch": True, "owners": []}
            if action == "render":
                return {"prompt": prompt, "tokens": list(prompt_tokens)}
            if action == "select":
                return {"tokens": list(held_tokens)}
            if action == "prefill":
                held_tokens = list(kwargs["tokens"])
                return {"prefill_seconds": 0.01, "prefill_tokens": len(held_tokens)}
            if action == "think":
                seen_sampling.append(dict(kwargs.get("sampling") or {}))
                held_tokens.append(1)
                return {"tokens": [1], "held": len(held_tokens), "done": True, "generation_seconds": 0.01}
            if action == "text":
                return {"content": "</think>\ncompleted ok"}
            raise AssertionError(f"unexpected action {action}")

        body = {
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
            "temperature": "warm",
            "top_p": 1.5,
            "top_k": "ten",
            "repeat_penalty": -1.0,
            "seed": 42,
            "max_tokens": -5,
        }
        cfg = {"namespace": "fixture", "model": "Qwen4", "chunk_tokens": 4, "snapshots": False}
        with patch.object(control_socket, "call", side_effect=fake_call):
            s1 = control_socket.step(cfg, "owner1", body, None)
            s2 = control_socket.step(cfg, "owner1", body, s1["state"])
        self.assertTrue(s2["done"])
        self.assertEqual(seen_sampling, [{"repeat_penalty": 1.0, "seed": 42}])
        adjusted_keys = {a["setting"] for a in s2["adjustments"]}
        self.assertEqual(adjusted_keys, {"temperature", "top_p", "top_k", "repeat_penalty", "max_tokens"})
        self.assertTrue(any("completed ok" in c for c in s2["chunks"]))


if __name__ == "__main__":
    unittest.main()
