"""Conversation preparation and Qwen-dialect output shared by native backends."""
from __future__ import annotations
import json
import os
import re


def prepare(conversation: dict) -> dict:
    messages = conversation["messages"]
    prefix = 0
    while prefix < len(messages) and messages[prefix].get("role") in ("system", "developer"):
        prefix += 1
    if prefix > 1 or (prefix and messages[0].get("role") == "developer"):
        if any(not isinstance(m.get("content"), str) for m in messages[:prefix]):
            raise ValueError("leading system/developer messages must contain text")
        messages = [{"role": "system", "content": "\n\n".join(m["content"] for m in messages[:prefix])},
                    *messages[prefix:]]
    body = {"messages": messages}
    # Empty interrupted steps are part of history, but have nothing to continue.
    if messages and messages[-1].get("role") == "assistant" and not any(
            messages[-1].get(key) for key in
            ("content", "reasoning_content", "reasoning", "tool_calls", "function_call", "refusal", "audio")):
        body.update(continue_final_message=False, add_generation_prompt=True)
    elif (len(messages) >= 2 and all(m.get("role") == "assistant" for m in messages[-2:])
            and not messages[-1].get("tool_calls")):
        body.update(continue_final_message=True, add_generation_prompt=False)
    if conversation.get("tools"):
        body["tools"] = conversation["tools"]
    if conversation.get("template"):
        body["chat_template_kwargs"] = conversation["template"]
    return body


def _tokenize(tokenize, text: str, *, allow_special: bool = False):
    if allow_special:
        try:
            return tokenize(text, allow_special=True)
        except TypeError:
            pass
    return tokenize(text)


def reader(conversation: dict, text: str, tokenize) -> dict:
    # A resumed assistant may already contain part of its reasoning. Detect
    # the opening of the current assistant, rather than requiring an empty
    # think block at the very end of the prompt. Supports `<think>` (with or
    # without trailing newline, e.g. pinned Qwen4 `<think>`/`</think>` and
    # Halogen `<think>\n`/`</think>`) plus bare `<think`/`</think` compatibility.
    assistant = text.rsplit("<|im_start|>assistant\n", 1)[-1]
    if assistant.startswith("<think>"):
        opening = "<think>\n" if assistant.startswith("<think>\n") else "<think>"
        close_marker = "</think>"
        thinking = "</think>" not in assistant
    elif assistant.startswith("<think"):
        opening = "<think\n" if assistant.startswith("<think\n") else "<think"
        close_marker = "</think"
        thinking = "</think" not in assistant
    else:
        opening = "<think>\n"
        close_marker = "</think>"
        thinking = False
    reader = {"thinking": thinking, "think_close_marker": close_marker,
              "tools": conversation.get("tools") or []}
    if reader["thinking"] and conversation.get("reasoning_budget") is not None:
        # Resolve model-specific tokens; never assume another tokenizer's special IDs.
        # Protocol markers explicitly request special recognition without BOS/EOS;
        # resumed reasoning data stays on ordinary allow_special=False tokenization.
        candidates = (close_marker, "</think>" if close_marker == "</think" else "</think")
        resolved_close = None
        marker = None
        for candidate in candidates:
            ids = _tokenize(tokenize, candidate, allow_special=True)
            if len(ids) == 1:
                resolved_close = candidate
                marker = ids
                break
        if marker is None:
            raise ValueError("Reasoning budgets require a single closing-think special token")
        close_text = f"\n{resolved_close}\n\n"
        reader.update(reasoning_budget=conversation["reasoning_budget"], think_end=marker[0],
                      think_close=_tokenize(tokenize, close_text, allow_special=True), think_close_text=close_text)
        if assistant != opening:
            reader["reasoning_used"] = max(0, len(_tokenize(tokenize, assistant[len(opening):], allow_special=False)))
    return reader


MARKERS = ("</think>", "</think", "<tool_call>")
END_OF_TURN = ("<|im_end|>", "<|endoftext|>")  # the model's end-of-turn tokens: the format, not the message


def _withhold(text: str, markers=MARKERS) -> str:
    """Drop a trailing partial marker, which the next tokens may complete."""
    if not markers:
        return text
    for cut in range(min(len(text), max(map(len, markers)) - 1), 0, -1):
        if any(marker.startswith(text[-cut:]) for marker in markers):
            return text[:-cut]
    return text


def _value(raw: str, schema: dict):
    if schema.get("type") == "string":
        return raw
    # XML parameters are scalar text, not necessarily JSON literals. Decode
    # booleans by their declared type so native True/False cannot become truthy strings.
    if schema.get("type") == "boolean" and raw.strip().lower() in ("true", "false"):
        return raw.strip().lower() == "true"
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def read(reader: dict, text: str, final: bool) -> dict:
    if not final:
        text = text.rstrip("\ufffd")  # a UTF-8 fragment must not be streamed as irreversible replacement text
    for end in END_OF_TURN:
        text = text.removesuffix(end)
    close_marker = reader.get("think_close_marker", "</think>")
    reasoning, rest = "", text
    closed = False
    if reader["thinking"]:
        if close_marker in text:
            closed = True
            reasoning, rest = text.split(close_marker, 1)
            if close_marker == "</think" and rest.startswith(">"):
                rest = rest[1:]
            rest = rest.lstrip("\n")
        else:
            reasoning, rest = (text if final else _withhold(text, (close_marker,))), ""
    content, calling, calls = rest.partition("<tool_call>") if reader.get("allow_tools", True) else (rest, "", "")
    if not final and not calling:
        content = _withhold(content, ("<tool_call>",))
    phase = "reasoning" if reader["thinking"] and not closed else "writing"
    thought = {"reasoning": reasoning.strip(), "content": content.rstrip("\n") if calling else content, "tool_calls": [],
               "phase": phase}
    if final and calling:
        schemas = {tool["function"]["name"]: tool["function"].get("parameters", {}).get("properties", {})
                   for tool in reader["tools"]}
        for index, call in enumerate(re.findall(r"<function=([^>\n]+)>\n(.*?)</function>", "<tool_call>" + calls, re.S)):
            name, body = call
            arguments = {key: _value(raw, schemas.get(name, {}).get(key, {}))
                         for key, raw in re.findall(r"<parameter=([^>\n]+)>\n(.*?)\n</parameter>", body, re.S)}
            thought["tool_calls"].append({"id": f"call_{index}_{os.urandom(4).hex()}", "type": "function",
                                          "function": {"name": name, "arguments": json.dumps(arguments)}})
    return thought
