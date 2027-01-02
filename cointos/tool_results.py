"""Purpose-specific agent receipts without echoed instructions or snapshots."""
MUTATIONS = frozenset({'complete_job','refresh_context','reset_context','finish_obligation','emit_event','ack_event','send_message','reply','raise_alarm','set_priority',
    'subscribe_events','unsubscribe_events','schedule_event','pause_schedule','resume_schedule',
    'cancel_schedule','report_result','report_evaluation','create_stream','configure_source',
    'remove_source','attachment_route','attachment_route_stop','attachment_retry'})
RECEIPT_FIELDS = ('id','seq','state','status','accepted','ok','queued','delivery','to','stream',
                  'type','publisher','causation','enabled','paused','outcome','error','operation','request','count','cron','daily','at','every_seconds','timezone','kind','duplicate','recorded_at','retried','delivered','spawn','missed','succeeded','failed','skipped','location','milestone','sent','priority','alarm')


def present(service,actor,name,value, *, include_result=False):
    if name == 'report_result' and isinstance(value,dict):
        record=value.get('record') or value.get('previous') or {}
        value={'duplicate':bool(value.get('duplicate')), **{key:record[key] for key in ('location','milestone','recorded_at') if key in record}}
    if name == 'attachment_retry' and isinstance(value,list):
        states={}
        for row in value:
            state=row.get('state','unknown');states[state]=states.get(state,0)+1
        value={'retried':len(value),'states':states}
    if name in MUTATIONS and isinstance(value,dict):
        receipt={k:value[k] for k in RECEIPT_FIELDS if k in value and (value[k] is None or isinstance(value[k],(str,int,float,bool)))}
        for key in ('subscriptions','deliveries'):
            if isinstance(value.get(key),list):receipt[key]=[{k:x[k] for k in ('id','stream','enabled','state','status','delivery_id','delivery_mode','require_ack','type','action') if k in x} for x in value[key] if isinstance(x,dict)]
        if name == 'ack_event' and isinstance(value.get('acknowledged'),list):receipt['acknowledged']=value['acknowledged']
        if name == 'reply':
            for key in ('handled', 'already_handled'):
                if isinstance(value.get(key), list):
                    receipt[key] = value[key]
        if name == 'attachment_retry' and isinstance(value.get('states'),dict):receipt['states']=value['states']
        value=receipt
    if name.startswith('telegram_') and name.removeprefix('telegram_').startswith(('send','edit','delete','set','answer','pin','unpin','ban','unban','restrict','promote','leave','approve','decline','revoke','stop','close','copy','forward')) and isinstance(value,dict):
        receipt = {key:value[key] for key in ('ok','error_code','description') if key in value}
        receipt['method'] = name.removeprefix('telegram_')
        result = value.get('result')
        if isinstance(result,dict):
            if 'message_id' in result:receipt['message_id']=result['message_id']
            if isinstance(result.get('chat'),dict):receipt['chat_id']=result['chat'].get('id')
        elif isinstance(result,list):
            receipt['message_ids']=[r['message_id'] for r in result if isinstance(r,dict) and 'message_id' in r]
        elif isinstance(result,bool):receipt['applied']=result
        for key in ('receipt_warning','receipt_error','parameters','error'):
            if key in value:receipt[key]=value[key]
        value=receipt
    if name == 'schedules' and isinstance(value,list):
        value=[{key:item[key] for key in ('id','enabled','paused','at','daily','cron','every_seconds','timezone','station','backend') if key in item} for item in value]
    if name == 'ephemeral_status' and isinstance(value, dict):
        result = value.get('result')
        value = dict(value)
        value['result_available'] = result is not None
        if not include_result:
            value.pop('result', None)
            if result is not None:
                value['result_read'] = {'tool': 'ephemeral_status', 'id': value.get('id'), 'include_result': True}
    if name in ('spawn_ephemeral','revive_ephemeral','control_ephemeral','list_ephemera') and isinstance(value, dict):
        value = {k:v for k,v in value.items() if k != 'result' and v is not None}
    if name == 'list_ephemera' and isinstance(value, dict):
        value = {**value, 'ephemera': [{key: item for key, item in row.items() if key not in ('result', 'ancestors')}
                                      for row in value.get('ephemera', [])]}
    return value


def _fields(row, keys):
    return {k: row[k] for k in keys if row.get(k) is not None}


def _directory(name, rows, options):
    """Collapse generated plumbing only after the caller's visibility checks."""
    from collections import Counter
    groups = Counter()
    result = []
    selected = options.get('stream')
    for row in rows:
        ident = row['id']
        stream = (row.get('stream') or '*') if name == 'list_subscriptions' else ident
        if selected and selected != stream:
            continue
        enabled = row.get('enabled', True)
        if 'enabled' in options and enabled != options['enabled']:
            continue
        if selected or options.get('detail'):
            result.append(row)
            continue
        if stream.startswith('agent.lifecycle.'):
            groups['lifecycle' if enabled else 'disabled_lifecycle'] += 1
        elif stream == 'agent.lifecycle' and ident.startswith('exhaustion.') and (row.get('equals') or {}).get('payload.job'):
            groups['respawn' if enabled else 'disabled_respawn'] += 1
        elif not enabled and 'enabled' not in options:
            groups['disabled'] += 1
        else:
            result.append(_fields(row, ('id','stream','type','action','delivery_mode','require_ack',
                                        'allowed_providers','enabled','result_stream','result_type')))
            for field in ('condition', 'equals'):
                if row.get(field):
                    result[-1]['has_' + field] = True
    if groups:
        result.append({'summary': dict(groups), 'expand': {'detail': True}})
    return result


def directory_view(name, value, options):
    if name in ('list_subscriptions', 'list_streams'):
        return _directory(name, value, options)
    if name == 'list_sources':
        rows = []
        for row in value:
            if options.get('stream') and row['stream'] != options['stream']:
                continue
            if 'enabled' in options and row.get('enabled', True) != options['enabled']:
                continue
            if options.get('detail'):
                rows.append(row)
            else:
                status = row.get('status') or {}
                rows.append({**_fields(row, ('id','kind','stream','enabled')), **_fields(status, ('ok','error'))})
        return rows
    if name == 'list_identities' and not options.get('detail'):
        return {'identities': [_fields(row, ('id','state')) for row in value['identities']],
                'ephemera': [_fields(row, ('id','name','title','state','online')) for row in value['ephemera']]}
    if name == 'attachment_status' and not options.get('detail'):
        from collections import Counter
        receipts = value['receipts']
        return {'rules': [_fields(r, ('id','enabled','destination','kinds','match_captionless_only')) for r in value['rules']],
                'counts': dict(Counter(r.get('status','unknown') for r in receipts)),
                'failed': [_fields(r, ('id','rule_id','error')) for r in receipts if r.get('status')=='failed']}
    return value
