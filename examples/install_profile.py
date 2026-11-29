"""Install and stage a portable agent bundle in an independent local profile."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from agent_events.context import atomic
from agent_runtime.client import call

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
parser.add_argument('--runtime-port',type=int,required=True)
parser.add_argument('--events-port',type=int,required=True)
args=parser.parse_args()
if not re.fullmatch('[A-Za-z0-9_-]+',args.name):parser.error('profile names use letters, digits, underscores and hyphens')
home=Path.home();bundle=json.loads(args.bundle.read_text());name=args.name
runtime_root=home/'.local/state/agent-runtime'/name;events_root=home/'.local/state/agent-events'/name
rurl='http://127.0.0.1:'+str(args.runtime_port);eurl='http://127.0.0.1:'+str(args.events_port)
backend={'mode':'request','location':args.location,'url':args.endpoint,'model':args.model,'context':131072,'output':32768}
if args.api_key_env: backend['api_key_env']=args.api_key_env
if args.session_header:
    backend.update(session_header=args.session_header,headers={'User-Agent':'agent-runtime/0.1'})
config={'backends':{args.backend:backend}}
configs=[(home/'.config/agent-runtime'/(name+'.json'),config),
    (home/'.config/agent-events'/(name+'.json'),{'runtime_url':rurl,'runtime_token_file':str(runtime_root/'token'),
        'global_tree':str(args.global_tree.expanduser().resolve()),'tool_providers':bundle.get('tool_providers',{})})]
for path,value in configs:
    if path.exists() and json.loads(path.read_text())!=value:raise ValueError('profile config differs: '+str(path))
    atomic(path,json.dumps(value,indent=2)+'\n')
environment=home/'.config/agent-runtime'/(name+'.env')
existing=environment.read_text() if environment.exists() else ''
lines=[line for line in existing.splitlines() if not line.startswith('AGENT_RUNTIME_PORT=')]
atomic(environment,'AGENT_RUNTIME_PORT='+str(args.runtime_port)+'\n'+'\n'.join(lines)+ ('\n' if lines else ''))
atomic(home/'.config/agent-events'/(name+'.env'),'AGENT_EVENTS_PORT='+str(args.events_port)+'\n')
units=home/'.config/systemd/user';units.mkdir(parents=True,exist_ok=True)
for unit in ('agent-runtime@.service', 'agent-events@.service'):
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
