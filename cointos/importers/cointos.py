"""Read a Coin profile/archive into a portable event bundle; never poll its bot."""
import hashlib
import json
from pathlib import Path


def export(root, profile, instructions, transfer_work=False):
    root=Path(root).expanduser().resolve()
    settings=json.loads((root/'config/coins'/ (profile+'.json')).read_text())
    name,ident=settings['name'],settings['identity']
    names={'Cointel Amateur':'Cointelamateur','Cointel Professional':'Cointelprofessional','Cointel Personal':'Cointelpersonal'}
    if ident in ('cointelamateur','cointelprofessional','cointelpersonal'):name=names.get(name,name)
    state=root/'state'/('coin-'+ident)
    credential_file=Path(settings['telegram_env']).expanduser()
    values={}
    for line in credential_file.read_text().splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key,value=line.split('=',1);values[key.strip()]=value.strip().strip('"').strip("'")
    users=[int(v) for v in values['AGENT_TELEGRAM_ALLOWED_USER_IDS'].replace(',',' ').split()]
    if len(users)!=1:
        raise ValueError('this source needs per-conversation bindings before multi-user migration')
    user=users[0]
    guards=[('inputs/intake.json','inputs'),('requests/requests.json','requests'),
        ('wakes/wakeups.json','wakeups'),('followups/followups.json','items'),('notifications/notifications.json','pending')]
    for filename,key in guards:
        if transfer_work and key in ('requests','wakeups','items'):continue
        path=state/filename
        if path.exists() and json.loads(path.read_text()).get(key):
            raise ValueError('source has pending work requiring a supported transfer: '+filename)
    routing=state/'routing/routes.json'
    if routing.exists() and json.loads(routing.read_text()).get('routes'):
        raise ValueError('standing attachment routes require an explicit event-source mapping')
    archive=state/('conversation-'+str(user)+'.jsonl')
    raw=archive.read_bytes() if archive.exists() else b''
    if raw and not raw.endswith(b'\n'):
        raise ValueError('source archive has an incomplete final record; preserve and reconcile it first')
    rows=[json.loads(line) for line in raw.splitlines() if line.strip()]
    chats={row.get('delivery_chat',user) for row in rows if row.get('delivery_chat') is not None}
    if len(chats)>1:
        raise ValueError('multiple chat scopes need separate conversation bindings')
    chat=next(iter(chats),user)
    station=str(Path(settings['station']).expanduser().resolve())
    stream='telegram.'+ident
    provider={'module':'cointos.telegram','env_file':str(credential_file),'user_id':user,
        'chat_id':chat,'file_root':station,'receipt_stream':stream+'.receipts'}
    runtime_settings=json.loads((root/'config/cointos.json').read_text())['coin']
    maximum,trim=runtime_settings['history_messages'],runtime_settings['history_trim_messages']
    events=[]
    for index,row in enumerate(rows):
        if row.get('role') not in ('user','assistant') or not isinstance(row.get('content'),str):
            raise ValueError('unsupported archive record; no historical record may be silently discarded')
        events.append({'id':'archive:'+ident+':'+str(user)+':'+str(index), 'stream':stream+'.history',
            'type':'message.received' if row['role']=='user' else 'message.delivered',
            'publisher':str(user) if row['role']=='user' else ident,'at':row['at'],
            'payload':{'text':row['content'],'role':row['role'],'chat_id':chat,
                'provenance':{'archive':str(archive),'index':index}}})
    intake_path=state/'inputs/intake.json'
    intake=json.loads(intake_path.read_text()) if intake_path.exists() else {}
    source={'id':ident+'.telegram','kind':'telegram','stream':stream+'.inbox','bot':ident,
        'env_file':str(credential_file),'allowed_users':users,'allowed_chats':[chat],'enabled':False,
        'updates':['message','edited_message','business_message','edited_business_message','callback_query','inline_query',
            'chosen_inline_result','shipping_query','pre_checkout_query','poll_answer','chat_join_request','my_chat_member',
            'chat_member','message_reaction','business_connection','purchased_paid_media']}
    bundle={'format':'cointos.bundle.v1',
        'identity':{'id':ident,'name':name,'station':ident,'backend':'local','tool_providers':['telegram'],
            'context':instructions.format(name=name,station=station),
            'event_history':{'max_events':maximum,'trim_events':trim,'include':[{'stream':stream+'.history'},
                {'stream':stream+'.inbox','equals':{'payload.route':'bound'}},{'stream':stream+'.receipts'},{'stream':'agent.messages','equals':{'payload.to':ident}},
                {'stream':'agent.jobs','equals':{'payload.parent':ident}},{'stream':'agent.schedule.'+ident}]}},
        'station':{'id':ident,'directory':station,'allowed_providers':['local'],'tools':['shell','read','edit','write','glob','grep','webfetch']},
        'tool_providers':{'telegram':provider},
        'streams':[{'id':stream+suffix} for suffix in ('.history','.inbox','.receipts')],
        'sources':[source], 'sinks':[{'id':ident+'.telegram','module':'cointos.telegram',**provider,
            'receipt_type':'telegram.message.delivered'}],
        'subscriptions':[{'id':ident+'.inbox','stream':stream+'.inbox','target':ident,'equals':{'payload.route':'bound'}},
            {'id':ident+'.receipts','stream':stream+'.receipts','target':ident,'type':'telegram.message.delivered'},
            {'id':ident+'.outbox','stream':'user.messages','sink':ident+'.telegram','equals':{'publisher':ident}}],
        'history_events':events,'cursor_seeds':{source['id']:{'offset':int(intake['offset'])}} if intake.get('offset') is not None else {},
        'provenance':{'adapter':'cointos-coin','profile':profile,'archive_sha256':hashlib.sha256(raw).hexdigest(),
            'archive_entries':len(rows),'legacy_management_tools':'replaced by new agent system'}}

    if transfer_work:
        from . import coin_work
        def load(relative,key):
            path=state/relative
            return json.loads(path.read_text()) if path.exists() else {'version':1,key:{}}
        bundle=coin_work.extend(bundle,load('wakes/wakeups.json','wakeups'),
            load('requests/requests.json','requests'),load('followups/followups.json','items'))
        provider_id='telegram_'+ident
        bundle['tool_providers']={provider_id:provider}
        bundle['identity']['tool_providers']=[provider_id]
        bundle['identity']['backend']='local_'+ident
        bundle['identity']['default_local_backend']='local_'+ident
        bundle['station']['knowledge_project']=station
        bundle['identity']['event_history']['include'].append({'stream':'agent.tasks','equals':{'payload.parent':ident}})
        bundle['streams'].append({'id':'agent.tasks'})
        bundle['subscriptions'].append({'id':'tasks.'+ident,'stream':'agent.tasks','target':ident,'equals':{'payload.parent':ident}})
        for stream in bundle['streams']:stream['allowed_providers']=['local']
        if not settings.get('retain_diagnostics',True):
            bundle['identity']['privacy']={'diagnostics':False,'completed_turns':'retain'}
        # Scheduled legacy station scopes are explicit, narrowed descendants of the parent's station.
        for subscription in bundle['subscriptions']:
            job=subscription.get('job')
            if not job:continue
            directory=Path(job.get('station') or station).expanduser().resolve()
            if not directory.is_relative_to(Path(station)):
                raise ValueError('scheduled job station needs explicit parent grant')
            if str(directory)!=station:
                station_id=ident+'.job.'+hashlib.sha256(str(directory).encode()).hexdigest()[:12]
                bundle.setdefault('stations',[]).append({**bundle['station'],'id':station_id,'directory':str(directory),'knowledge_project':str(directory)})
                bundle['identity'].setdefault('spawn_stations',[]).append(station_id)
                job['station_id']=station_id
    return bundle
