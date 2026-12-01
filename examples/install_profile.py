"""Install and stage a portable agent bundle in an independent local profile."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from cointos.context import atomic
from cointos_scheduler.client import call

parser=argparse.ArgumentParser()
parser.add_argument('--name',required=True)
parser.add_argument('--bundle',type=Path,required=True)
parser.add_argument('--endpoint',required=True)
parser.add_argument('--model',required=True)
parser.add_argument('--location',choices=['local','hosted'],required=True)
parser.add_argument('--backend',default='local')
parser.add_argument('--global-tree',type=Path,default=Path.home()/'.knowledge')
parser.add_argument('--api-key-env')
parser.add_argument('--session-header')
parser.add_argument('--scheduler-port',type=int,required=True)
parser.add_argument('--cointos-port',type=int,required=True)
args=parser.parse_args()
if not re.fullmatch('[A-Za-z0-9_-]+',args.name):parser.error('profile names use letters, digits, underscores and hyphens')
home=Path.home();bundle=json.loads(args.bundle.read_text());name=args.name
runtime_root=home/'.local/state/cointos-scheduler'/name;events_root=home/'.local/state/cointos'/name
rurl='http://127.0.0.1:'+str(args.scheduler_port);eurl='http://127.0.0.1:'+str(args.cointos_port)
backend={'mode':'request','location':args.location,'url':args.endpoint,'model':args.model,'context':131072,'output':32768}
if args.api_key_env: backend['api_key_env']=args.api_key_env
if args.session_header:
    backend.update(session_header=args.session_header,headers={'User-Agent':'cointos-scheduler/0.1'})
config={'backends':{args.backend:backend}}
configs=[(home/'.config/cointos-scheduler'/(name+'.json'),config),
    (home/'.config/cointos'/(name+'.json'),{'scheduler_url':rurl,'scheduler_token_file':str(runtime_root/'token'),
        'global_tree':str(args.global_tree.expanduser().resolve()),'tool_providers':bundle.get('tool_providers',{})})]
for path,value in configs:
    if path.exists() and json.loads(path.read_text())!=value:raise ValueError('profile config differs: '+str(path))
    atomic(path,json.dumps(value,indent=2)+'\n')
environment=home/'.config/cointos-scheduler'/(name+'.env')
existing=environment.read_text() if environment.exists() else ''
lines=[line for line in existing.splitlines() if not line.startswith('COINTOS_SCHEDULER_PORT=')]
atomic(environment,'COINTOS_SCHEDULER_PORT='+str(args.scheduler_port)+'\n'+'\n'.join(lines)+ ('\n' if lines else ''))
atomic(home/'.config/cointos'/(name+'.env'),'COINTOS_PORT='+str(args.cointos_port)+'\n')
units=home/'.config/systemd/user';units.mkdir(parents=True,exist_ok=True)
for unit in ('cointos-scheduler@.service', 'cointos@.service'):
    shutil.copyfile(Path(__file__).resolve().parents[1]/'systemd'/unit,units/unit)
subprocess.run(['systemctl','--user','daemon-reload'],check=True)
for component,url in [('runtime',rurl),('events',eurl)]:
    subprocess.run(['systemctl','--user','start','agent-'+component+'@'+name+'.service'],check=True)
    deadline=time.monotonic()+20
    while time.monotonic()<deadline:
        try:
            root=runtime_root if component=='runtime' else events_root
            token=(root/'token').read_text().strip()
            call(url,token,'health');break
        except (OSError,ValueError):time.sleep(.2)
    else:raise RuntimeError('profile service did not become healthy: '+component)
token=(events_root/'token').read_text().strip()
print(json.dumps(call(eurl,token,'imports/check',bundle),indent=2))
print(json.dumps(call(eurl,token,'imports',bundle),indent=2))
print('Profile staged. Sources remain disabled; activate through imports/'+bundle['identity']['id']+'/activate after ownership handoff.')
