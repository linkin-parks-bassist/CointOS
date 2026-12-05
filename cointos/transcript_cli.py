"""CLI transcript exporter and indexed turn-log viewer for OpenCode V2 messages."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys


def _unwrap_messages(messages) -> list[dict]:
    if isinstance(messages, dict):
        inner = messages.get('messages')
        if isinstance(inner, list):
            return [m for m in inner if isinstance(m, dict)]
        return []
    if isinstance(messages, list):
        return [m for m in messages if isinstance(m, dict)]
    return []


def _format_ts(raw) -> str | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    sec = float(raw) / 1000.0 if raw > 1e12 else float(raw)
    return datetime.fromtimestamp(sec, tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')


def _normalize_part(part) -> dict | None:
    if isinstance(part, str):
        return {'type': 'text', 'text': part} if part else None
    if not isinstance(part, dict):
        return None
    kind = str(part.get('type') or '')
    if kind in ('text', 'reasoning'):
        text = str(part.get('text') or '')
        return {'type': kind, 'text': text}
    if kind in ('tool', 'tool-invocation', 'tool_call', 'tool-call'):
        state = part.get('state') if isinstance(part.get('state'), dict) else {}
        return {
            'type': 'tool',
            'name': str(part.get('tool') or part.get('name') or part.get('toolName') or 'unknown'),
            'status': str(state.get('status') or part.get('status') or ''),
            'title': state.get('title') or part.get('title'),
            'input': state.get('input') if 'input' in state else part.get('input', part.get('args')),
            'output': (state['output'] if 'output' in state else state['content'] if 'content' in state
                       else part.get('output', part.get('result'))),
            'error': state.get('error') if 'error' in state else part.get('error'),
        }
    if kind in ('tool-result', 'tool_result'):
        return {
            'type': 'tool',
            'name': str(part.get('tool') or part.get('name') or part.get('toolName') or 'unknown'),
            'status': 'error' if part.get('isError') or part.get('error') else 'completed',
            'title': None,
            'input': None,
            'output': part.get('output', part.get('result', part.get('content'))),
            'error': part.get('error'),
        }
    if kind == 'file':
        return {
            'type': 'file',
            'filename': str(part.get('filename') or part.get('url') or 'file'),
            'mime': part.get('mime'),
        }
    return {'type': kind or 'unknown', 'raw': part}


def _normalize_message(msg: dict, index: int) -> dict:
    info = msg.get('info') if isinstance(msg.get('info'), dict) else {}
    role = str(msg.get('type') or msg.get('role') or info.get('role') or 'unknown')
    time_obj = msg.get('time') if isinstance(msg.get('time'), dict) else (info.get('time') if isinstance(info.get('time'), dict) else {})
    created = _format_ts(time_obj.get('created', msg.get('at')))

    parts: list[dict] = []
    if isinstance(msg.get('parts'), list):
        for raw in msg['parts']:
            norm = _normalize_part(raw)
            if norm is not None:
                parts.append(norm)
    elif isinstance(msg.get('content'), list):
        for raw in msg['content']:
            norm = _normalize_part(raw)
            if norm is not None:
                parts.append(norm)
    elif isinstance(msg.get('content'), str) and msg['content']:
        parts.append({'type': 'text', 'text': msg['content']})
    elif isinstance(msg.get('text'), str) and msg['text']:
        parts.append({'type': 'text', 'text': msg['text']})

    return {
        'index': index,
        'id': msg.get('id') or info.get('id'),
        'role': role,
        'created': created,
        'parts': parts,
    }


def _stringify(value, max_len: int | None = None) -> str:
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if max_len is not None and len(text) > max_len:
        return text[: max_len - 1] + '…'
    return text


def format_transcript(messages, fmt: str = 'text') -> str:
    """Format OpenCode V2 messages as plain text, markdown, or JSON."""
    normalized = [_normalize_message(m, i) for i, m in enumerate(_unwrap_messages(messages))]
    if fmt == 'json':
        return json.dumps(normalized, indent=2, ensure_ascii=False)
    if fmt not in ('text', 'markdown'):
        raise ValueError(f'unsupported transcript format: {fmt!r}')

    blocks: list[str] = []
    for item in normalized:
        ts = f' ({item["created"]})' if item['created'] else ''
        if fmt == 'markdown':
            lines = [f'## [{item["index"]}] {item["role"].capitalize()}{ts}']
            for part in item['parts']:
                ptype = part['type']
                if ptype == 'text' and part['text']:
                    lines.append(part['text'])
                elif ptype == 'reasoning' and part['text']:
                    lines.append(f'> Reasoning: {part["text"]}')
                elif ptype == 'tool':
                    status = f' ({part["status"]})' if part.get('status') else ''
                    lines.append(f'- **Tool `{part["name"]}`**{status}')
                    if part.get('input') is not None:
                        lines.append(f'```json\n{_stringify(part["input"])}\n```')
                    if part.get('output') is not None:
                        lines.append(f'```\n{_stringify(part["output"])}\n```')
                    if part.get('error') is not None:
                        lines.append(f'Error: `{_stringify(part["error"])}`')
                elif ptype == 'file':
                    lines.append(f'- File: `{part["filename"]}`')
            blocks.append('\n\n'.join(lines))
        else:
            lines = [f'[{item["index"]}] {item["role"].upper()}{ts}']
            for part in item['parts']:
                ptype = part['type']
                if ptype == 'text' and part['text']:
                    lines.append(part['text'])
                elif ptype == 'reasoning' and part['text']:
                    lines.append(f'[reasoning] {part["text"]}')
                elif ptype == 'tool':
                    status = f' ({part["status"]})' if part.get('status') else ''
                    summary = f'[tool: {part["name"]}{status}]'
                    if part.get('input') is not None:
                        summary += f' input={_stringify(part["input"], 160)}'
                    if part.get('output') is not None:
                        summary += f' output={_stringify(part["output"], 160)}'
                    if part.get('error') is not None:
                        summary += f' error={_stringify(part["error"], 160)}'
                    lines.append(summary)
                elif ptype == 'file':
                    lines.append(f'[file: {part["filename"]}]')
            blocks.append('\n'.join(lines))

    return '\n\n'.join(blocks)


def format_turn_log(messages, index: int | None = None, limit: int = 20, max_part_chars: int = 4000) -> str:
    """Format either an indexed one-line turn summary or bounded details for one turn."""
    normalized = [_normalize_message(m, i) for i, m in enumerate(_unwrap_messages(messages))]
    if index is not None:
        resolved = len(normalized) + index if index < 0 else index
        if resolved < 0 or resolved >= len(normalized):
            raise IndexError(f'turn index {index} out of range (-{len(normalized)}..{max(0, len(normalized) - 1)})')
        item = normalized[resolved]
        ts = f' ({item["created"]})' if item['created'] else ''
        lines = [f'Turn [{item["index"]}] {item["role"].upper()}{ts}']
        for part in item['parts']:
            ptype = part['type']
            if ptype == 'text' and part['text']:
                lines.append(_stringify(part['text'], max_part_chars))
            elif ptype == 'reasoning' and part['text']:
                lines.append(f'[reasoning] {_stringify(part["text"], max_part_chars)}')
            elif ptype == 'tool':
                status = f' ({part["status"]})' if part.get('status') else ''
                lines.append(f'[tool: {part["name"]}{status}]')
                if part.get('input') is not None:
                    lines.append(f'  input: {_stringify(part["input"], max_part_chars)}')
                if part.get('output') is not None:
                    lines.append(f'  output: {_stringify(part["output"], max_part_chars)}')
                if part.get('error') is not None:
                    lines.append(f'  error: {_stringify(part["error"], max_part_chars)}')
            elif ptype == 'file':
                lines.append(f'[file: {part["filename"]}]')
        return '\n'.join(lines)

    window = normalized[-limit:] if limit and limit > 0 else normalized
    lines = []
    for item in window:
        texts = [p['text'].strip().replace('\n', ' ') for p in item['parts'] if p['type'] == 'text' and p.get('text')]
        tools = [p['name'] for p in item['parts'] if p['type'] == 'tool']
        preview = _stringify(' '.join(texts), 100) if texts else ''
        if tools:
            tool_note = f'tools: {", ".join(tools)}'
            preview = f'{preview} [{tool_note}]' if preview else f'[{tool_note}]'
        if not preview:
            preview = '(empty)'
        lines.append(f'[{item["index"]}] {item["role"]}: {preview}')
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Format OpenCode V2 transcripts and turn logs.')
    parser.add_argument('path', nargs='?', help='Path to transcript JSON file (defaults to stdin).')
    parser.add_argument('--format', dest='fmt', choices=('text', 'markdown', 'json'), default='text')
    parser.add_argument('--turn-log', action='store_true', help='Show compact indexed turn log.')
    parser.add_argument('--index', type=int, default=None, help='Inspect a single 0-based turn index.')
    parser.add_argument('--limit', type=int, default=20, help='Maximum turns to show in turn log.')
    args = parser.parse_args(argv)

    raw = Path(args.path).read_text(encoding='utf-8') if args.path else sys.stdin.read()
    data = json.loads(raw)
    if args.turn_log or args.index is not None:
        print(format_turn_log(data, index=args.index, limit=args.limit))
    else:
        print(format_transcript(data, fmt=args.fmt))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())


def require_agent_selection(body):
    """Agent reads must name a turn or a deliberate half-open turn span."""
    has_index = 'index' in body
    has_span = 'span' in body
    if has_index == has_span:
        raise ValueError('Choose index (e.g. -1 for latest turn) or span {start,end}; implicit full transcript reads are forbidden')
    if has_index and type(body['index']) is not int:
        raise ValueError('index must be an integer')
    if has_span:
        span = body['span']
        if not isinstance(span, dict) or set(span) != {'start','end'} or any(type(span[k]) is not int for k in span):
            raise ValueError('span must contain integer start and end (end exclusive)')


def agent_selection(messages, body):
    require_agent_selection(body)
    messages = _unwrap_messages(messages)
    total = len(messages)
    fmt = body.get('format','log')
    if fmt not in ('log','text','markdown','json','raw'):
        raise ValueError('unsupported transcript format')
    if 'index' in body:
        start = body['index'] if body['index'] >= 0 else total + body['index']
        end = start + 1
    else:
        start,end = (body['span'][key] for key in ('start','end'))
        start = total + start if start < 0 else start
        end = total + end if end < 0 else end
    if not 0 <= start < end <= total:
        raise ValueError(f'turn selection out of range; transcript has {total} turns')
    if 'span' in body and total > 1 and start == 0 and end == total:
        raise ValueError('span selects the full transcript; choose a narrower turn span or index')
    selected = messages[start:end]
    if fmt == 'log':
        content = '\n\n'.join(format_turn_log(messages,index=index) for index in range(start,end))
    elif fmt == 'raw':
        content = selected
    else:
        content = format_transcript(selected,fmt=fmt)
    return {'format':fmt,'total_turns':total,'span':{'start':start,'end':end},'transcript':content}
