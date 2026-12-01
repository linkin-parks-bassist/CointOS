"""Exclusive transport ownership transfer with explicit, recoverable intent."""
import importlib
import json
from pathlib import Path
import subprocess
from .context import atomic


def systemctl(*args):
    return subprocess.run(['systemctl','--user',*args],check=True,capture_output=True,text=True).stdout.strip()


def transfer(config, api):
    receipt = next((item for item in api('events','imports') if item['id']==config['identity']),None)
    marker=Path(config['marker']).expanduser();dropin=Path(config['dropin']).expanduser()
    outstanding = [item for instance in api('runtime','instances')
        for item in api('runtime','instances/' + instance['id'] + '/requests')
        if receipt and instance['id']==receipt.get('instance') and item['state'] in ('queued','running','interrupted','failed')]
    if outstanding:
        raise ValueError('finish or reconcile target validation work before ownership handoff')
    previous=json.loads(marker.read_text()) if marker.exists() else {}
    enabled=previous.get('source_enabled')
    if enabled is None:
        value=subprocess.run(['systemctl','--user','is-enabled',config['source_unit']],capture_output=True,text=True)
        enabled=value.stdout.strip()=='enabled'
    systemctl('stop',config['source_unit'])
    if receipt is None or receipt['state'] != 'active':
        try:
            exporter=config['exporter']
            bundle=importlib.import_module(exporter['module']).export(**exporter['arguments'])
            api('events','imports/check',bundle)
            receipt=api('events','imports',bundle)
        except Exception:
            # No target source was enabled; the original consumer can safely resume.
            if marker.exists():
                marker.unlink()
                dropin.unlink(missing_ok=True)
                systemctl('daemon-reload')
            systemctl('start',config['source_unit'])
            raise
    ownership={'identity':config['identity'],'source_unit':config['source_unit'],
        'source_enabled':enabled,'target_units':config['target_units'],'state':'transferring',
        'event_seq':max((event['seq'] for event in api('events','events')),default=0)}
    atomic(marker,json.dumps(ownership,indent=2)+'\n')
    atomic(dropin,'[Unit]\nConditionPathExists=!'+str(marker)+'\n')
    systemctl('daemon-reload')
    systemctl('disable',config['source_unit'])
    systemctl('enable',*config['target_units'])
    if receipt is None or receipt['state'] != 'active':
        receipt=api('events','imports/'+config['identity']+'/activate',{})
    ownership['state']='active'
    atomic(marker,json.dumps(ownership,indent=2)+'\n')
    return {'state':'active','identity':config['identity'],'source_unit':config['source_unit'],
        'target_units':config['target_units'],'history_events':receipt['history_events']}


def rollback(config, api):
    if config.get('shared_target'):
        raise ValueError('shared controller reverse transfer requires identity-scoped reconciliation; no services changed')
    # Reverse transfer after new user work needs a source-format adapter, not a
    # blind service restart that silently abandons newly received requests.
    marker=Path(config['marker']).expanduser();dropin=Path(config['dropin']).expanduser()
    ownership=json.loads(marker.read_text())
    if (ownership.get('identity') != config['identity'] or ownership.get('source_unit') != config['source_unit']
            or ownership.get('target_units') != config['target_units'] or 'event_seq' not in ownership):
        raise ValueError('ownership receipt needs reconciliation before rollback')
    fresh=[event for event in api('events','events') if event['seq'] > ownership['event_seq']]
    uncertain=[row for row in api('events','deliveries') if row['status'] in ('pending','admitting','sending','uncertain','evaluating')]
    if fresh or uncertain:
        raise ValueError('new input or unresolved delivery needs reverse-transfer reconciliation; both stores remain intact')
    systemctl('stop',config['target_units'][-1])
    for instance in api('runtime','instances'):
        if instance['state']!='deleted':
            api('runtime','instances/'+instance['id']+'/stop',{})
    systemctl('stop',config['target_units'][0])
    systemctl('disable',*config['target_units'])
    marker.unlink();dropin.unlink()
    systemctl('daemon-reload')
    if ownership['source_enabled']:
        systemctl('enable',config['source_unit'])
    systemctl('start',config['source_unit'])
    return {'state':'rolled_back','source_unit':config['source_unit'],'target_state_retained':True}
