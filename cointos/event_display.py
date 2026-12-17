"""Readable event bodies, independent of the archive and dispatch schema."""


def fields(value):
    """Render structured data as indented fields, retaining input order."""
    if not isinstance(value, (dict, list)):
        if value is None:
            return '—'
        return str(value).lower() if isinstance(value, bool) else str(value)
    if not value:
        return '(empty)'
    lines = []
    items = value.items() if isinstance(value, dict) else ((None, item) for item in value)
    for key, item in items:
        label = '•' if key is None else str(key).replace('_', ' ').capitalize() + ':'
        body = fields(item)
        if isinstance(item, (dict, list)) and item:
            lines.append(label + '\n' + '\n'.join('  ' + line for line in body.splitlines()))
        else:
            lines.append(label + ' ' + body)
    return '\n'.join(lines)


def job_id(event):
    stream = str(event.get('stream') or '')
    payload = event.get('payload')
    if (stream == 'agent.jobs' or stream.startswith('agent.lifecycle.')) and isinstance(payload, dict):
        job = payload.get('job')
        if isinstance(job, str) and job and str(event.get('type')).startswith('ephemeral.'):
            return job


def mapping(value):
    return value if isinstance(value, dict) else {}


def report(result):
    if not isinstance(result, dict):
        return fields(result)
    output = result.get('output')
    status = mapping(result.get('status'))
    instance = mapping(status.get('instance'))
    request = mapping(result.get('request'))
    data = mapping(output)
    text = (data.get('text') or mapping(data.get('output')).get('text')
            or (output if isinstance(output, str) else None)
            or instance.get('result') or data.get('summary') or result.get('text') or output)
    error = request.get('error') or instance.get('last_error') or instance.get('configuration_error')
    parts = []
    if error:
        parts.append('Error: ' + fields(error))
    if text and text != error:
        parts.append(fields(text).strip())
    if data.get('truncated'):
        parts.append('[Output truncated]')
    if not parts and not {'status', 'input_counts', 'request', 'output'}.intersection(result):
        return fields(result)
    return '\n\n'.join(parts) or 'No output reported.'


def job_brief(event, job):
    payload = event['payload']
    ident = payload['job']
    name = job.get('name') or payload.get('name')
    title = job.get('title') or payload.get('title')
    label = ' — '.join(dict.fromkeys(' '.join(item.split()) for item in (name, title)
                                    if isinstance(item, str) and item.strip()))
    if not label:
        label = 'Job ' + (ident[-8:] if ident.startswith('event_') else ident)
    phase = event['type'].removeprefix('ephemeral.')
    phase = {'complete': 'completed', 'died': 'stopped unexpectedly'}.get(phase, phase)
    phase = phase.replace('.', ' ').replace('_', ' ')
    if event['stream'] == 'agent.jobs':
        heading = 'Job result' if phase == 'completed' else 'Job result · ' + phase
        return heading, label + '\n\n' + report(payload.get('result'))
    details = {key: value for key, value in mapping(payload.get('details')).items()
               if key not in ('runtime_revision', 'runtime_phase', 'request')}
    return 'Job ' + phase, label + ('\n' + fields(details) if details else '')
