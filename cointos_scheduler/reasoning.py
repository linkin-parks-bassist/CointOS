"""Reasoning-effort token caps and incomplete-response detection."""
from __future__ import annotations
import sys

EFFORT_CAPS: dict[str, int] = {
    'low': 1024,
    'medium': 1536,
    'high': 3072,
    'xhigh': 4096,
}


def resolve_cap(effort_or_int: str | int | None) -> int | None:
    """Resolve a named reasoning effort or positive integer into a token cap.

    Defaults-first: invalid or unknown optional values emit a warning and
    retain the default (None / uncapped) rather than failing the request.
    """
    if effort_or_int is None:
        return None
    if isinstance(effort_or_int, bool):
        print(f'cointos_scheduler.reasoning: ignoring invalid reasoning cap {effort_or_int!r}; using default None', file=sys.stderr)
        return None
    if isinstance(effort_or_int, int):
        if effort_or_int > 0:
            return effort_or_int
        print(f'cointos_scheduler.reasoning: ignoring non-positive reasoning cap {effort_or_int!r}; using default None', file=sys.stderr)
        return None
    if isinstance(effort_or_int, str):
        key = effort_or_int.strip().lower()
        if key in EFFORT_CAPS:
            return EFFORT_CAPS[key]
        if key.isdigit():
            value = int(key)
            if value > 0:
                return value
        print(f'cointos_scheduler.reasoning: ignoring unknown reasoning effort {effort_or_int!r}; using default None', file=sys.stderr)
        return None
    print(f'cointos_scheduler.reasoning: ignoring unsupported reasoning effort type {type(effort_or_int).__name__}; using default None', file=sys.stderr)
    return None


def apply_reasoning_cap(
    body: dict,
    effort: str | int | None = None,
    cap: str | int | None = None,
) -> dict:
    """Return a copy of request body with resolved reasoning budget metadata."""
    updated = dict(body)
    existing_reasoning = updated.get('reasoning')
    reasoning_meta = dict(existing_reasoning) if isinstance(existing_reasoning, dict) else {}

    source = cap if cap is not None else effort
    if source is None:
        source = updated.get('reasoning_effort') or reasoning_meta.get('effort')

    resolved = resolve_cap(source)
    if resolved is None:
        return updated

    reasoning_meta['max_tokens'] = resolved
    if isinstance(effort, str) and effort.strip().lower() in EFFORT_CAPS:
        effort_name = effort.strip().lower()
        reasoning_meta['effort'] = effort_name
        updated['reasoning_effort'] = effort_name

    updated['reasoning'] = reasoning_meta
    updated['reasoning_max_tokens'] = resolved
    return updated


def _has_visible_content(content) -> bool:
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        for part in content:
            if isinstance(part, str) and part.strip():
                return True
            if isinstance(part, dict):
                text = part.get('text')
                if isinstance(text, str) and text.strip():
                    return True
                if part.get('type') not in (None, 'text', 'reasoning', 'thinking'):
                    return True
    return False


def is_incomplete_response(choice: dict | None, finish_reason: str | None = None) -> bool:
    """Return True for empty or reasoning-only replies unless finish_reason explains it."""
    if not isinstance(choice, dict):
        return finish_reason not in ('length', 'tool_calls')

    reason = finish_reason if finish_reason is not None else choice.get('finish_reason')
    if reason in ('length', 'tool_calls'):
        return False

    message = choice.get('message')
    if not isinstance(message, dict):
        delta = choice.get('delta')
        message = delta if isinstance(delta, dict) else choice

    if _has_visible_content(message.get('content')):
        return False

    tool_calls = message.get('tool_calls')
    if isinstance(tool_calls, list) and len(tool_calls) > 0:
        return False
    if isinstance(message.get('function_call'), dict) and message['function_call']:
        return False

    return True


def qwen4_options(body, template):
    """Resolve Qwen4-35B-A3B template, thinking budget and sampler together."""
    meta = body.get('reasoning')
    meta = meta if isinstance(meta, dict) else {}
    level = body.get('reasoning_effort') or meta.get('effort') or template.get('reasoning_effort') or 'low'
    level = str(level).strip().lower()
    if body.get('enable_thinking', template.get('enable_thinking')) is False:
        level = 'off'
    if level not in ('low', 'high', 'xhigh', 'off'):
        print(f'Qwen4: unknown effort {level!r}, using low', file=sys.stderr)
        level = 'low'
    thinking = level != 'off'
    template = dict(template, reasoning_effort=level, enable_thinking=thinking)
    cap = None
    if thinking:
        explicit = body.get('reasoning_max_tokens', meta.get('max_tokens'))
        cap = resolve_cap(explicit) or EFFORT_CAPS[level]
    defaults = dict(temperature=1.0 if thinking else 0.7, top_p=0.95 if thinking else 0.8,
                    top_k=20, min_p=0.0, presence_penalty=0.0 if thinking else 1.5,
                    repeat_penalty=1.0)
    return template, cap, defaults
