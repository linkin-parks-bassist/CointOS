"""Register interactive external harness sessions as temporary CointOS ephemera."""
import contextlib
import json
import os
from pathlib import Path
import re
import secrets
import time
from . import storage as dbs, backend_access

SAFE_ID = re.compile(r'[^A-Za-z0-9._-]+')


def is_alive(record):
    if not isinstance(record, dict) or record.get('state') != 'active':
        return False
    pid = record.get('pid')
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _normalize_id(raw, client='opencode'):
    prefix = client + '_'
    if raw:
        cleaned = SAFE_ID.sub('-', str(raw).strip()).strip('.-')[:48]
        if cleaned:
            return cleaned if cleaned.startswith(prefix) else prefix + cleaned
    return prefix + secrets.token_hex(6)


def resource_guidance():
    from . import system_knowledge
    return (
        'For durable observations use create_stream({id}), configure_source({id,kind:"filesystem",'
        'stream,path,glob}), then subscribe_events({streams:[stream]}). '
        'Use list_sources for health and remove_source to disable a producer. '
        'Resources belong to your stable session/job origin; no persistent identity row is needed. '
        'Relative paths use your working directory and protected roots remain excluded. '
        'Sources survive disconnect, while external-session subscriptions are disabled on disconnect. '
        'Keep durable handling instructions in the owning project knowledge tree. '
        f'Public CointOS knowledge: {system_knowledge.root()}; '
        'read how/do/agents/create/event/streams.md with the knowledge-tree tools for source kinds, '
        'ownership and recovery. Refresh tools/list after a controller upgrade.'
    )


def _init_temp_knowledge(folder, ident, directory, locality, client='opencode'):
    label = 'OpenCode' if client == 'opencode' else 'Codex' if client == 'codex' else client
    kt_dir = folder / '.knowledge'
    for branch in ('how', 'what', 'where', 'why', 'does', 'is'):
        (kt_dir / branch).mkdir(parents=True, exist_ok=True)
    where = kt_dir / 'where/am/i.md'
    where.parent.mkdir(parents=True, exist_ok=True)
    if not where.exists():
        where.write_text(
            f'You are a temporary interactive {label} session (`{ident}`) registered as an ephemeral agent in CointOS '
            f'(working directory: `{directory}`, inference locality: `{locality}`).\n\n'
            f'This private knowledge tree (`{kt_dir}`) is temporary scratch memory for this session only. '
            'Promote durable facts to the project or global knowledge tree rather than leaving them here.\n\n'
            'Use the `cointos` MCP tools (`session_info`, `list_identities`, `send_message`, `reply`, `inbox`, `list_backends`, '
            '`list_streams`, `emit_event`) to discover and communicate with other non-sandboxed CointOS agents.\n\n'
            + resource_guidance() + '\n'
        )
    return kt_dir


def register(service, body, tool_token_fn):
    body = body if isinstance(body, dict) else {}
    client = str(body.get('client') or 'opencode')
    if not re.fullmatch(r'[a-z][a-z0-9-]*', client):
        raise ValueError('invalid external client name')
    label = 'OpenCode' if client == 'opencode' else 'Codex' if client == 'codex' else client
    directory = str(Path(body.get('directory') or Path.home()).expanduser().resolve())
    ppid = body.get('ppid') if isinstance(body.get('ppid'), int) else None
    raw_id = body.get('id')
    # If an MCP subprocess registers without an explicit session ID, reuse its parent OpenCode server's active opencode_ses_* session.
    if client == 'opencode' and (not raw_id or str(raw_id).startswith('interactive_')) and ppid:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            matches = [
                item for item in dbs.objects(db, 'ephemera')
                if item.get('driver') == 'external' and item.get('id', '').startswith('opencode_ses_')
                and item.get('pid') == ppid and is_alive(item)
            ]
        if matches:
            matches.sort(key=lambda x: x.get('updated_at', 0), reverse=True)
            chosen = matches[0]
            return {
                'id': chosen['id'],
                'token': tool_token_fn(service, chosen['id']),
                'url': service['url'],
                'knowledge_tree': chosen.get('knowledge_tree'),
                'locality': chosen.get('backend_location', 'hosted'),
                'directory': chosen.get('directory', directory),
                'temporary': True,
                'notice': f"Bound to active CointOS session `{chosen['id']}`.",
            }
    ident = _normalize_id(raw_id, client)
    locality = body.get('locality', 'hosted')
    if locality not in ('local', 'hosted'):
        locality = 'hosted'
    provider = str(body.get('provider') or ('local' if locality == 'local' else 'openai' if client == 'codex' else 'github-copilot'))
    backend = str(body.get('backend') or ('local' if locality == 'local' else f'{provider}/default'))
    title = str(body.get('title') or f'{label} session {ident}')
    raw_slug = body.get('slug') or title
    slug = SAFE_ID.sub('-', str(raw_slug).lower()).strip('.-')[:64] or ident

    folder = service['root'] / 'ephemera' / ident
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    kt_dir = _init_temp_knowledge(folder, ident, directory, locality, client)

    now = time.time()
    record = {
        'id': ident,
        'origin': ident,
        'driver': 'external',
        'client': client,
        'parent': '__interactive__',
        'standalone': True,
        'state': 'active',
        'admission': 'accepted',
        'backend': backend,
        'backend_location': locality,
        'provider': provider,
        'directory': directory,
        'knowledge_tree': str(kt_dir),
        'title': title,
        'slug': slug,
        'pid': body.get('pid') if isinstance(body.get('pid'), int) else None,
        'ppid': ppid,
        'temporary': True,
        'created_at': now,
        'updated_at': now,
    }
    # A replacement MCP can register the same thread before the old one exits.
    if client == 'codex':
        record['registration_id'] = secrets.token_hex(16)
    actor = {
        'id': ident,
        'identity': '__interactive__',
        'execution': ident,
        'ephemeral': True,
        'external': True,
        'locality': locality,
        'provider': provider,
        'directory': directory,
        'knowledge_tree': str(kt_dir),
    }
    with dbs.transaction(service['root']) as db:
        prior = dbs.get(db, 'ephemera', ident)
        if prior and prior.get('created_at'):
            record['created_at'] = prior['created_at']
        if prior and prior.get('name'):
            record['name'] = prior['name']
        else:
            from . import names
            taken = {item.get('name', '') for item in dbs.objects(db, 'ephemera') if item.get('name')}
            taken |= {item['id'] for item in dbs.objects(db, 'identities')}
            record['name'] = body.get('name') or names.invent(taken)
        from cointos_router.policy import directory_allowed_providers
        backend_access.create(db, ident, directory_allowed_providers(directory))
        dbs.put(db, 'ephemera', ident, record)
        dbs.put(db, 'actors', ident, actor)

    return {
        'id': ident,
        **({'registration_id': record['registration_id']} if client == 'codex' else {}),
        'name': record['name'],
        'slug': slug,
        'token': tool_token_fn(service, ident),
        'url': service['url'],
        'knowledge_tree': str(kt_dir),
        'locality': locality,
        'directory': directory,
        'temporary': True,
        'notice': (
            f'Registered with CointOS as temporary interactive ephemeral `{ident}`. '
            f'Temporary private knowledge tree: `{kt_dir}` (ephemeral scratch only). ' + resource_guidance()
        ),
    }


def disconnect(service, ident, registration_id=None):
    now = time.time()
    with dbs.transaction(service['root']) as db:
        record = dbs.get(db, 'ephemera', ident)
        if record is None or (registration_id is not None and record.get('registration_id') != registration_id):
            return {'id': ident, 'disconnected': False}
        record['state'] = 'complete'
        record['disconnected_at'] = now
        record['updated_at'] = now
        dbs.put(db, 'ephemera', ident, record)
        for sub in dbs.active_interactive_subscriptions(db, [ident]):
            sub['enabled'] = False
            dbs.put(db, 'subscriptions', sub['id'], sub)
        for prefix in ('messages.', 'exhaustion.', 'job.lifecycle.'):
            sub_id = prefix + ident
            sub = dbs.get(db, 'subscriptions', sub_id)
            if sub and sub.get('enabled', True):
                sub['enabled'] = False
                dbs.put(db, 'subscriptions', sub_id, sub)
    return {'id': ident, 'disconnected': True, 'state': 'complete'}


def list_active(root):
    with contextlib.closing(dbs.reader(root)) as db:
        # Use the partial external-session index and preserve primary-key order.
        rows = db.execute(
            "SELECT body FROM objects INDEXED BY idx_ephemera_external_ppid "
            "WHERE kind='ephemera' AND json_extract(body, '$.driver')='external' "
            "AND json_extract(body, '$.state')='active' ORDER BY id")
        return [json.loads(row[0]) for row in rows]
