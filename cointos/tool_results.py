"""Purpose-specific agent receipts without echoed instructions or snapshots."""
MUTATIONS = frozenset({'complete_job','refresh_context','finish_obligation','emit_event','ack_event','send_message','reply','set_priority',
    'subscribe_events','unsubscribe_events','schedule_event','pause_schedule','resume_schedule',
    'cancel_schedule','report_result','report_evaluation','create_stream','configure_source',
    'remove_source','attachment_route','attachment_route_stop','attachment_retry'})
RECEIPT_FIELDS = ('id','seq','state','status','accepted','ok','queued','delivery','to','stream',
                  'type','publisher','causation','enabled','paused','outcome','error','operation','request','count','cron','daily','at','every_seconds','timezone','kind','duplicate','recorded_at','retried','succeeded','failed','skipped','location','milestone','sent','priority','weight')


def present(service,actor,name,value, *, include_result=False):
    if name == 'report_result' and isinstance(value,dict):
        record=value.get('record') or {}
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
        elif isinstance(result,bool):receipt['applied']=result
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
    if name == 'list_ephemera' and isinstance(value, dict):
        value = {**value, 'ephemera': [{key: item for key, item in row.items() if key not in ('result', 'ancestors')}
                                      for row in value.get('ephemera', [])]}
    return value
