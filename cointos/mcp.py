"""Station tool server: caller identity is bound by its configured bearer credential."""
import base64
import binascii
import errno
import http.client
import json
import os
from pathlib import Path
import sys
import threading
import uuid
import time
import urllib.error
import urllib.request
import urllib.parse
from cointos_scheduler.client import call


def tool(name, description, properties, required=()):
    return {'name': name, 'description': description, 'inputSchema': {'type': 'object',
        'properties': properties, 'required': list(required), 'additionalProperties': False}}



TOOLS = [
    tool('create_stream','Create a durable named event stream owned by your persistent identity or stable job/session origin; no persistent identity is required. Creating a stream does not start a producer; use configure_source and subscribe_events as needed.',
         {'id':{'type':'string'},'local_only':{'type':'boolean'},
          'truncate':{'type':'boolean','description':'Set false to inject the complete rendered body without a character limit.'},
          'preempt':{'type':'boolean','description':'Interactive OpenCode pre-empts active work by default. Set false to steer at the next model call. Omit on update to keep the existing setting.'},
          'burst_seconds':{'type':'number','minimum':0,'description':'Show body only for consecutive same-kind events from one publisher within this gap. Zero keeps every header.'},
          'delivery_mode':{'type':'string','enum':['inject','queue']}},('id',)),
    tool('configure_source','Create or edit one of your durable event producers. Supports filesystem (inotify), timer, metric (edge-triggered system-metric watch with sustain/cooldown), startup and plugin sources. Reusing an owned id updates it; unchanged producers keep their cursor.',
         {'id':{'type':'string'},'kind':{'type':'string','enum':['filesystem','timer','metric','startup','plugin']},'stream':{'type':'string'},
          'enabled':{'type':'boolean'},'poll_seconds':{'type':'number','exclusiveMinimum':0},
          'path':{'type':'string'},'glob':{'type':'string'},'file':{'type':'boolean','description':'Optional hint for an absent file. Existing paths determine file versus folder automatically.'},'initial':{'type':'string','enum':['baseline','all']},
          'at':{'type':['string','number']},'daily':{'type':'string'},'every_seconds':{'type':'number'},'cron':{'type':'string'},'timezone':{'type':'string'},
          'missed':{'type':'string','enum':['catch_up','latest']},'message':{'type':'string'},
          'when':{'type':['string','object'],'description':'Composable model-free condition for timer/metric sources: shorthand string (e.g. "gpu.busy_percent <= 5 and time.is_night == 1") or object {metric|path, op, value} / {all:[...]} / {any:[...]} / {not:{...}}. Call list_metrics for names.'},
          'trigger':{'type':'string','enum':['enter','exit','change','while'],'description':'For kind="metric": fire on enter (default, false->true), exit (true->false), change (both edges), or while (repeatedly while true).'},
          'for_seconds':{'type':'number','minimum':0,'description':'For kind="metric": condition must stay true for at least this many seconds before entering.'},
          'cooldown_seconds':{'type':'number','minimum':0,'description':'For kind="metric": minimum seconds between emitted metric events.'},
          'plugin':{'type':'string'},'parameters':{'type':'object'}},('id','kind','stream')),
    tool('list_sources', 'List owned sources and health. Filter by stream or enabled. Set detail=true for observation times and provider scope.', {'stream': {'type': 'string'}, 'enabled': {'type': 'boolean'}, 'detail': {'type': 'boolean'}}),
    tool('list_subscriptions', 'List enabled subscriptions and counts of disabled and automatic lifecycle entries. Set detail=true for individual rows with filters, or select one stream. Filter by enabled if needed.', {'stream': {'type': 'string'}, 'enabled': {'type': 'boolean'}, 'detail': {'type': 'boolean'}}),
    tool('remove_source','Disable one of your event producers while retaining its cursor and delivery receipts.',{'id':{'type':'string'}},('id',)),
    tool('obligations','List your retained ongoing user instructions.',{}),
    tool('finish_obligation','Finish a retained instruction once its requested outcome is complete.',{'id':{'type':'string'}},('id',)),

    tool('subscribe_events','Subscribe yourself to existing streams with optional type/equals/when filters and delivery mode. Pass when ({metric|path|field, op, value} or {all/any/not}) for model-free gating. Set result_stream (without condition) to deterministically emit derived events into another stream with zero model calls (supports chaining up to depth 8). Set condition and result_stream for an ephemeral semantic evaluator. Set require_ack=true to retain deliveries until ack_event.',
         {'streams':{'type':'array','items':{'type':'string'},'minItems':1},'type':{'type':'string'},'equals':{'type':'object'},
          'when':{'type':['string','object'],'description':'Optional model-free condition gate: shorthand string (e.g. "gpu.busy_percent <= 5" or "payload.load <= 5") or object {metric|path|field, op, value} / {all/any/not}.'},
          'delivery_mode':{'type':'string','enum':['inject','queue']},'require_ack':{'type':'boolean'},'condition':{'type':'string'},'result_stream':{'type':'string'},'result_type':{'type':'string'},'emit_payload':{'type':'object','description':'Extra fields merged into derived events when using deterministic result_stream without condition.'},'evaluator_backend':{'type':'string'},'evaluator_station':{'type':'string'}},('streams',)),
    tool('unsubscribe_events','Disable your matching stream subscriptions. A job keeps its addressed parent-message inbox until completion.',{'streams':{'type':'array','items':{'type':'string'},'minItems':1},'type':{'type':'string'},'equals':{'type':'object'}},('streams',)),
    tool('wait_for_events','Suspend this agent tool call until a matching event or addressed message is admitted to the same conversation. Optionally subscribe to multiple streams and send parent_message to your immediate parent explaining the wait. Returns no content; no inference runs while waiting. Do not end a turn to simulate waiting. This does not complete an ephemeral job.',{'streams':{'type':'array','items':{'type':'string'}},'type':{'type':'string'},'equals':{'type':'object'},'id':{'type':'string'},'parent_message':{'type':'string'}}),
    tool('refresh_context','Save durable knowledge and the remaining plan first. Request a fresh context for your persistent identity or non-compacting local job with a handoff describing the next step and tree addresses. Call this last, then end your turn. CointOS waits while the turn is measurably working; if it cannot finish, it continues from the handoff in a fresh context.',{'handoff':{'type':'string','description':'Next step and relevant knowledge-tree addresses for the fresh context.'}},('handoff',)),
    tool('reset_context','Replace your own persistent identity context with a genuinely empty slate carrying no handoff prose. Takes no arguments (passing handoff is rejected) and emits a normal context.refreshed lifecycle observation. Call this last, then end your turn.',{}),
    tool('complete_job','Finish your own assigned CointOS job and deliver the verified result through its lifecycle stream. This ends the job and revokes its tools.',{'result':{'type':'string'},'id':{'type':'string'}},('result',)),
    tool('list_metrics', 'List named host and scheduler system metrics (gpu.*, memory.*, cpu.*, disk.*, network.*, scheduler.*, time.*) usable in model-free when conditions on schedule_event, configure_source(kind="timer"|"metric"), and subscribe_events.',
         {'group': {'type': 'string', 'enum': ['gpu', 'memory', 'cpu', 'disk', 'network', 'scheduler', 'time']},
          'include_values': {'type': 'boolean', 'description': 'Include live sampled values (default true).'}}),
    tool('list_streams', 'List permitted streams. Per-ephemeral lifecycle streams are counted. Set detail=true or select an exact stream for rows.', {'stream': {'type': 'string'}, 'detail': {'type': 'boolean'}}),
    tool('list_identities', 'List visible identities and ephemeral contacts. Set detail=true for station, directory and provider metadata.', {'detail': {'type': 'boolean'}}),
    tool('session_info', 'Return your CointOS agent/ephemeral ID, station, effective scheduling priority, and registration metadata.', {}),
    tool('create_station', 'Create a child spawn station for a directory already within one of your granted stations, inheriting its forbidden_roots and tool ceilings, and grant it to your spawn_stations without interrupting delivery.',
         {'id': {'type': 'string'}, 'directory': {'type': 'string'}, 'knowledge': {'type': 'boolean'},
          'knowledge_project': {'type': 'string'}, 'tools': {'type': 'array', 'items': {'type': 'string'}},
          'agent_tools': {'type': 'array', 'items': {'type': 'string'}}}, ('id', 'directory')),
    tool('get_provider_usage', 'Check live provider usage, remaining allowance, rate limits and reset times for your station. Pass provider="openai" to check OpenAI. Omit it for an overview.',
         {'provider': {'type': 'string'}, 'station': {'type': 'string'}}),
    tool('list_backends', 'List models permitted for a child in your station or another granted spawn station. Filter by provider for a smaller result. Set budget=true for shared usage and reference token prices. Add detail=true for raw allowances and per-model usage. For usage alone use get_provider_usage. Read “how to launch a CointOS child” for exact call arguments. The local backend is operator-managed. An unknown allowance or price gives no assurance of available or free inference.',
         {'station': {'type': 'string'}, 'compaction': {'type': 'boolean'}, 'provider': {'type': 'string'}, 'budget': {'type': 'boolean'}, 'detail': {'type': 'boolean'}}),
    tool('revive_ephemeral','Revive your completed job (by id or generated name) from retained conversation/tree artifacts into a new incarnation. Old completion remains immutable; omitted text waits for your message. Reuse operation on retry.',{'id':{'type':'string'},'operation':{'type':'string'},'text':{'type':'string'}},('id','operation')),
    tool('list_ephemera', 'List your ephemera with their id, generated name, title, state, backend, priority, and created_at. Defaults to active ephemera. Use state="all" for retained history and optional offset/limit for a slice.',
         {'state': {'type': 'string', 'enum': ['active', 'all', 'completed', 'failed', 'stopped', 'paused']},
          'limit': {'type': 'integer', 'minimum': 1}, 'offset': {'type':'integer','minimum':0}}, ()),
    tool('ephemeral_status', 'Inspect your child job by id or generated name. Set include_result=true to read its recorded completion result.',
         {'id': {'type': 'string'}, 'include_result': {'type': 'boolean'}}, ('id',)),
    tool('read_transcript', 'Read a deliberately selected turn or span from a job transcript. Supply index (-1 is latest) or span {start,end}, end exclusive. Full transcript reads are forbidden in every format.',
         {'id': {'type': 'string'}, 'format': {'type': 'string', 'enum': ['text', 'markdown', 'json', 'log']},
          'index': {'type': 'integer'}, 'span': {'type': 'object', 'properties': {'start': {'type': 'integer'}, 'end': {'type': 'integer'}}, 'required': ['start','end'], 'additionalProperties': False}}, ('id',)),
    tool('control_ephemeral','Control one of your jobs (by id or generated name) through the authoritative runtime; reuse operation on retry. Pass hereditary=true with action="pause" to also pause all active descendants until this job resumes.',{'id':{'type':'string'},'action':{'type':'string','enum':['pause','resume','stop','delete']},'operation':{'type':'string'},'hereditary':{'type':'boolean'}},('id','action')),
    tool('set_priority', 'Change runtime local-inference scheduling priority for yourself (omit id) or an owned ephemeral child (pass id or generated name). Higher priority increases lottery share and admission precedence. Defaults: identities 1000, interactive 100, ephemera 2. Operators can override scheduled jobs and direct children by identity or disable runtime control.',
         {'id': {'type': 'string', 'description': 'Optional owned child job ID or generated name; omit to update your own execution.'},
          'priority': {'type': 'number', 'exclusiveMinimum': 0}}, ('priority',)),
    tool('read_event', 'Read an archived event from your own or delegated context. For [#42 ...] pass id as the number 42. Original string IDs also work.', {'id': {'type': ['integer', 'string']}}, ('id',)),
    tool('read_previous_transcript', 'Read selected turns from this identity’s prior execution. Require index (-1 is latest) or span {start,end}, end exclusive. Raw and JSON also obey the selection; full transcript reads are forbidden.',
         {'execution': {'type': 'string'}, 'format': {'type': 'string', 'enum': ['log', 'text', 'markdown', 'json', 'raw']},
          'index': {'type': 'integer'}, 'span': {'type': 'object', 'properties': {'start': {'type': 'integer'}, 'end': {'type': 'integer'}}, 'required': ['start','end'], 'additionalProperties': False}}, ()),
    tool('emit_event', 'Deliberately publish an event into an existing stream. Returns durable acceptance, not subscriber completion.',
         {'stream': {'type': 'string'}, 'type': {'type': 'string'}, 'payload': {'type': 'object'}, 'id': {'type': 'string'},
          'causation': {'type': 'string'}}, ('stream', 'type', 'payload')),
    tool('send_message', 'Backend-agnostic messaging tool: send an addressed message to an agent identity, a dashboard/Hub mailbox, or a proactive message to "user" across Hub/dashboard-chat and Telegram (Telegram can be turned off with nothing lost). Preserve reply_to for threaded replies. Use reply(message_ids=[...], text="...") to answer received user messages and mark them handled — send_message({"to":"user", ...}) without reply_to does NOT mark received messages handled (passing reply_to with a Hub evt_ ID marks that event handled). Managed agents can send files to "user" or mailbox:dashboard-chat with attachments:[{path:"/granted/file.png"}] and optional text. Reuse id only for an unchanged retry.',
         {'to': {'type': 'string'}, 'text': {'type': 'string'}, 'id': {'type': 'string'}, 'reply_to': {'type': 'string'},
          'attachments': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
              'properties': {'path': {'type': 'string'}, 'id': {'type': 'string'}},
              'oneOf': [{'required': ['path']}, {'required': ['id']}]}}}, ('to',)),
    tool('read_attachment', 'Hub/dashboard-chat-specific: save an addressed Hub/dashboard-chat attachment (from mailbox:dashboard-chat or worker chat events) to a new file in a writable station directory. For Telegram-specific file_id downloads, use telegram_download_file.',
         {key: {'type': 'string'} for key in ('event_id', 'id', 'destination')}, ('event_id', 'id', 'destination')),
    tool('reply', 'Backend-agnostic user-chat and agent reply tool with handled tracking and reply_to threading across Hub/dashboard-chat and Telegram (Telegram can be turned off with nothing lost). Pass message_ids (CointOS evt_ IDs for Hub/dashboard-chat mailbox:dashboard-chat or agent messages, or Telegram-specific integer telegram message_id values) and optional text; use separate calls for different conversations. Marks received user messages handled on both Hub/dashboard-chat and Telegram — for Telegram, this is the only tool that marks received messages handled (send_message alone does not). Hub/dashboard-chat-specific: when replying to mailbox:dashboard-chat, optional attachments:[{path:"/granted/file.png"}] (same shape as send_message) may be passed with or without text; attachments are rejected on non-mailbox/Telegram routes. Omit text (or pass "") with no attachments to mark handled silently without sending a message (e.g. when already answered via media, reaction, or another send path). Calling reply again with new text for an already-handled ID still delivers the text because only handled-state marking is deduplicated. Reuse id only for an unchanged retry.',
         {'message_ids': {'type': 'array', 'items': {'type': ['integer', 'string']}, 'minItems': 1},
          'text': {'type': 'string'}, 'id': {'type': 'string'},
          'attachments': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
              'properties': {'path': {'type': 'string'}, 'id': {'type': 'string'}},
              'oneOf': [{'required': ['path']}, {'required': ['id']}]}}}, ('message_ids',)),
    tool('inbox', 'Read this identity’s addressed message events after a returned sequence cursor. Reading does not prove action.',
         {'after': {'type': 'integer', 'minimum': 0}}),
    tool('ack_event', 'Acknowledge delivery of an event addressed to you by the delivery_id included in its payload. Acknowledgement is per subscription, so acknowledging one subscription never clears another subscriber\'s delivery. Pass one delivery_id or a list.',
         {'delivery_id':{'type':['string','array'],'items':{'type':'string'},'minItems':1}},('delivery_id',)),
    tool('spawn_ephemeral', 'Delegate one job. Read “how to launch a CointOS child” for the exact call arguments. Choose an exact backend ID from list_backends for the target station. Select local for operator-managed local inference; model loading and unloading belong to the operator. On a station with hosted options, first call list_backends with budget=true. Budget fit is required for hosted work. Estimate the total draw at the model’s rates, including parallel jobs. Compare it with remaining allowance, time until the tightest reset and expected work before then. Keep headroom for the user and other jobs. Choose the smallest current model that meets both the task and budget. Unknown allowance does not establish budget fit. If no hosted choice fits, consider suitable local inference, a smaller job or a later reset. Give the child a short title and a concrete task. Use the returned ID with ephemeral_status, send_message or control_ephemeral. The child reports completion to its direct parent.',
         {'text': {'type': 'string'}, 'title': {'type': 'string', 'description': 'Short descriptive purpose for the child window title (e.g. "Audit unit definitions"). Always provide this so the viewer title bar shows "OC | Name — Title" instead of only the generated name.'}, 'id': {'type': 'string', 'description': 'Optional retry key, not a name. Omit for a new job; reuse only for identical arguments.'}, 'backend': {'type': 'string', 'description': 'Exact backend ID from list_backends for the target station. Automatic first-response fallback can only use permitted local backends.'}, 'station': {'type':'string'}, 'include_event_history': {'type': 'boolean'}, 'configuration': {'type':'object','properties':{'priority':{'type':'number','exclusiveMinimum':0},'local_agent_exempt':{'type':'boolean'},'instructions':{'type':'string'},'agent_tools':{'type':'array','items':{'type':'string'}},'parent_knowledge':{'type':'string','enum':['none','read','read_write']},'notify_parent':{'type':'boolean'},'tools':{'type':'array','items':{'type':'string'}},'compaction':{'type':'boolean','description':'Defaults to off for local children. Hosted backends require compaction.'},'event_delivery':{'type':'string','enum':['inject','queue']},'stream_event_delivery':{'type':'object','additionalProperties':{'type':'string','enum':['inject','queue']}}},'additionalProperties':False}}, ('text', 'backend')),
    tool('schedule_event', 'Register a requested future event for yourself, or set spawn=true (with optional backend/station) to launch an ephemeral on each trigger without waking yourself.',
        {'id': {'type': 'string'}, 'message': {'type': 'string'}, 'at': {'type': ['string', 'number']},
         'public_purpose': {'type': 'string', 'maxLength': 160, 'description':
             'Always give the operator a plain one-line description of what runs, starting with a verb. Visible in the dashboard and Hub; omit private details.'},
         'every_seconds': {'type': 'number', 'exclusiveMinimum': 0}, 'daily': {'type': 'string'}, 'cron': {'type':'string'},
         'timezone': {'type': 'string'}, 'missed': {'type': 'string', 'enum': ['catch_up', 'latest']},
         'when': {'type': ['string', 'object'], 'description': 'Optional composable model-free gate evaluated before firing: shorthand string (e.g. "gpu.busy_percent <= 5 and time.is_night == 1") or object {metric|path, op, value} / {all/any/not}. Unmet ticks are skipped without waking any agent.'},
         'spawn': {'type': 'boolean'}, 'backend': {'type': 'string'}, 'station': {'type': 'string'},
         'instructions': {'type': 'string'}, 'notify_parent': {'type': 'boolean'}}, ('id', 'message')),
    tool('schedules', 'List your retained schedules and whether they are enabled.', {}),
    tool('pause_schedule', 'Pause one of your schedules without cancelling its configuration.', {'id': {'type': 'string'}}, ('id',)),
    tool('resume_schedule', 'Resume one of your paused schedules.', {'id': {'type': 'string'}}, ('id',)),
    tool('cancel_schedule', 'Disable one of your schedules without removing its receipts.', {'id': {'type': 'string'}}, ('id',)),
    tool('attachment_route', 'Backend-agnostic: register a standing rule to copy incoming captionless attachments (from Hub/dashboard-chat or Telegram) to a destination directory.',
         {'id': {'type': 'string'}, 'destination': {'type': 'string'}, 'kinds': {'type': 'array', 'items': {'type': 'string'}}, 'captionless_only': {'type': 'boolean'}}, ('id', 'destination')),
    tool('attachment_route_stop', 'Backend-agnostic: disable a standing attachment routing rule.', {'id': {'type': 'string'}}, ('id',)),
    tool('attachment_status', 'Backend-agnostic: show attachment routing rules, outcome counts and failures across Hub/dashboard-chat and Telegram. Set detail=true for full receipts.', {'detail': {'type': 'boolean'}}),
    tool('attachment_retry', 'Backend-agnostic: retry failed attachment route deliveries whose staged file still exists.', {}),
    tool('report_result', 'Record a user-visible result announcement by (location, milestone) to suppress duplicate reports across rolling history.',
         {'location': {'type': 'string'}, 'milestone': {'type': 'string'}, 'summary': {'type': 'string'}}, ('location', 'milestone')),
    tool('report_evaluation', 'Report the assigned event condition as confirmed, not_met or indeterminate. A confirmed result requires evidence references; do not emit the target event yourself.',
         {'outcome': {'type': 'string', 'enum': ['confirmed', 'not_met', 'indeterminate']},
          'evidence': {'type': 'array', 'items': {'type': 'object'}}, 'finding': {'type': 'string'}}, ('outcome', 'evidence'))]


# Keep the top-level object schema directly visible to native Code Mode.
# The handler validates that question or its query alias is supplied.

def _connection_setting(name):
    # Retained worker bindings predate the CointOS environment variable names.
    return os.environ.get('COINTOS_' + name) or os.environ['AGENT_EVENTS_' + name]


def _token():
    session_file = os.environ.get('COINTOS_SESSION_FILE')
    if session_file:
        try:
            data = json.loads(Path(session_file).read_text())
            if isinstance(data, dict) and data.get('token'):
                return data['token']
        except Exception:
            pass
    return _connection_setting('TOKEN')


def _call_with_connect_retry(url, token, action, arguments, *, timeout):
    """Reconnect before admission, or replay a durable message operation."""
    deadline = time.monotonic() + min(timeout, 10)
    delay = 0.25
    while True:
        try:
            return call(url, token, action, arguments, timeout=timeout)
        except (OSError, http.client.RemoteDisconnected) as error:
            refused = isinstance(error, urllib.error.URLError) and getattr(error.reason, 'errno', None) == errno.ECONNREFUSED
            replayable = action in ('tools/send_message', 'tools/reply') and bool(arguments.get('id')) and (
                isinstance(error, (ConnectionError, http.client.RemoteDisconnected)) or
                isinstance(error, urllib.error.URLError) and isinstance(error.reason, (ConnectionError, http.client.RemoteDisconnected)))
            if not (refused or replayable) or time.monotonic() + delay > deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 1)
        except ValueError as error:
            if not str(error).startswith('HTTP 503: scheduler temporarily unavailable') or time.monotonic() + delay > deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 1)



def _provider_content(result):
    """Recognize the adapter text/image envelope; other JSON remains tool data."""
    if (not isinstance(result, dict) or set(result) - {'content', 'isError'}
            or not isinstance(result.get('content'), list)
            or not isinstance(result.get('isError', False), bool)):
        return False
    for block in result['content']:
        if not isinstance(block, dict):
            return False
        if block.get('type') == 'text' and isinstance(block.get('text'), str):
            continue
        if (block.get('type') != 'image' or not isinstance(block.get('data'), str)
                or not isinstance(block.get('mimeType'), str)
                or not block['mimeType'].startswith('image/') or not block['mimeType'][6:]):
            return False
        try:
            base64.b64decode(block['data'], validate=True)
        except (ValueError, binascii.Error):
            return False
    return True


def respond(request, token=None):
    method = request['method']
    if method == 'initialize':
        return {'protocolVersion': request.get('params', {}).get('protocolVersion', '2024-11-05'),
                'capabilities': {'tools': {'listChanged': True}}, 'serverInfo': {'name': 'cointos', 'version': '2.0.0'}}
    if method == 'tools/list':
        token = token or _token()
        list_timeout = float(os.environ.get('COINTOS_TIMEOUT', '30'))
        catalog = _call_with_connect_retry(_connection_setting('URL'), token, 'tools/catalog', {}, timeout=list_timeout)
        return {'tools': catalog}
    if method == 'ping':
        return {}
    if method == 'tools/call':
        token = token or _token()
        parameters = request['params']
        raw_args = parameters.get('arguments')
        if raw_args is None:
            arguments = {}
        elif isinstance(raw_args, dict):
            arguments = dict(raw_args)
        else:
            return {'isError': True, 'content': [{'type': 'text', 'text': 'tool arguments must be an object'}]}
        waiting=parameters['name']=='wait_for_events'
        if waiting or parameters['name'] in ('send_message', 'reply'):
            arguments.setdefault('id',uuid.uuid4().hex)
        try:
            call_timeout = None if waiting else float(os.environ.get('COINTOS_TIMEOUT', '120'))
            retry_delay = 0.25
            while True:
                try:
                    request_call = call if waiting else _call_with_connect_retry
                    result = request_call(_connection_setting('URL'), token,
                                          'tools/' + parameters['name'], arguments, timeout=call_timeout)
                    break
                except (OSError,ValueError) as error:
                    if not waiting or (isinstance(error,ValueError) and not str(error).startswith(('HTTP 408:','HTTP 429:','HTTP 500:','HTTP 502:','HTTP 503:','HTTP 504:'))):raise
                    time.sleep(retry_delay)  # Reattach the same durable wait after controller replacement.
                    retry_delay = min(retry_delay * 2, 5.0)
            if waiting or parameters['name']=='complete_job':return {'content': []}
            if not any(tool['name'] == parameters['name'] for tool in TOOLS) and _provider_content(result):
                return result
            response = {'content': [{'type': 'text', 'text': json.dumps(result)}]}
            if parameters['name'].startswith('telegram_') and isinstance(result, dict) and result.get('ok') is False:
                response['isError'] = True
            return response
        except Exception as error:
            return {'isError': True, 'content': [{'type': 'text', 'text': str(error)}]}
    raise ValueError('unknown MCP method')


def tool_events(after):
    query=urllib.parse.urlencode({'stream':'system.tools','after':after,'follow':1})
    request=urllib.request.Request(_connection_setting('URL').rstrip('/')+'/events?'+query,
                                  headers={'Authorization':'Bearer '+_connection_setting('TOKEN')})
    with urllib.request.urlopen(request,timeout=30) as response:
        for line in response:
            if line.startswith(b'data:'):
                yield json.loads(line[5:])


def watch_tools(stop, send, interval=1):
    """Follow durable catalog invalidations; tools/list remains authoritative."""
    after=None
    while not stop.is_set():
        try:
            if after is None:
                baseline=call(_connection_setting('URL'),_connection_setting('TOKEN'),
                              'tools/version',{},timeout=15)
                after=baseline['seq']
            for event in tool_events(after):
                if stop.is_set():return
                if event['seq']<=after:continue
                if event['type']=='tools.changed':
                    send({'jsonrpc':'2.0','method':'notifications/tools/list_changed'})
                after=event['seq']
        except (OSError,ValueError,KeyError):
            pass  # Retain the durable cursor through controller restarts/errors.
        stop.wait(interval)


def main(request_observer=None):
    lock=threading.Lock()
    stop=threading.Event()
    watcher=None
    def send(message):
        with lock:print(json.dumps(message),flush=True)
    def dispatch(request, token=None):
        try:
            send({'jsonrpc':'2.0','id':request['id'],'result':respond(request, token)})
        except Exception as error:
            send({'jsonrpc':'2.0','id':request['id'],'error':{'code':-32602,'message':str(error)}})
    try:
        for line in sys.stdin:
            request = None
            try:
                request = json.loads(line)
                token = request_observer(request) if request_observer else None
                if 'id' not in request:
                    if request.get('method')=='notifications/initialized' and watcher is None:
                        watcher=threading.Thread(target=watch_tools,args=(stop,send),daemon=True)
                        watcher.start()
                    continue
                if request.get('method')=='tools/call' and request.get('params',{}).get('name')=='wait_for_events':
                    threading.Thread(target=dispatch,args=(request,token),daemon=True).start()
                    continue
                response = {'jsonrpc': '2.0', 'id': request['id'], 'result': respond(request, token)}
            except Exception as error:
                response = {'jsonrpc': '2.0', 'id': request.get('id') if isinstance(request, dict) else None,
                            'error': {'code': -32602, 'message': str(error)}}
            send(response)
    finally:
        stop.set()
        if watcher is not None:watcher.join(timeout=4)


if __name__ == '__main__':
    main()
