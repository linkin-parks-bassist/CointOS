"""Bind an existing OpenCode provider to this runtime without changing its store."""
import argparse
import hashlib
import hmac
import json
from pathlib import Path
from . import client, store

# Each native client gets a stable scheduler/cache identity for its lifetime.
PLUGIN='''import { randomUUID } from "node:crypto";
export default {
  id: "cointos-scheduler-client",
  async setup(ctx) {
    const client = randomUUID();
    await ctx.session.hook("model.request", event => {
      event.headers["X-Agent-Client"] = client;
    });
  },
};
'''


def configure(url,root,path,*,backend='local',provider='runtime-local'):
    key=(root/'token').read_text().strip()
    backends=client.call(url,key,'backends')
    shape=backends.get(backend,{})
    if shape.get('location')!='local':raise ValueError('select a configured local backend')
    ident='opencode-'+provider
    existing=next((row for row in client.call(url,key,'instances') if row['id']==ident),None)
    if existing:
        if existing.get('driver')!='external' or existing['backend']!=backend or existing['state']!='idle':
            raise ValueError('existing client binding has different configuration or an explicit hold')
    else:
        client.call(url,key,'instances',{'id':ident,'backend':backend,'driver':'external','priority':-1,
            'privacy':{'diagnostics':False},'station':{'directory':str(Path.home()),'tools':[],'allowed_providers':['local']}})
    settings=json.loads(path.read_text()) if path.exists() else {}
    plugin=path.parent/'plugins/cointos-scheduler-client';plugin.mkdir(parents=True,exist_ok=True)
    (plugin/'index.mjs').write_text(PLUGIN);(plugin/'package.json').write_text('{"type":"module"}')
    prior=settings.setdefault('providers',{}).get(provider,{})
    settings['providers'][provider]={**prior,'name':'Local runtime',
        'package':'@opencode/ai/providers/openai-compatible',
        'settings':{**prior.get('settings',{}),'baseURL':url.rstrip('/')+'/v1',
            'apiKey':hmac.new(key.encode(),ident.encode(),hashlib.sha256).hexdigest(),
            'timeout':False,'headerTimeout':False,'chunkTimeout':False},
        'models':{'default':{'name':'Local runtime','limit':{
            'context':shape.get('context',131072),'output':shape.get('output',8192)}}}}
    plugins=settings.setdefault('plugins',[])
    if str(plugin) not in plugins:plugins.append(str(plugin))
    path.parent.mkdir(parents=True,exist_ok=True)
    store.atomic_json(path,settings)
    return ident


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url',default='http://127.0.0.1:4210')
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--backend',default='local')
    parser.add_argument('--provider',default='runtime-local')
    args=parser.parse_args()
    ident=configure(args.url,args.root.expanduser(),args.config.expanduser(),backend=args.backend,provider=args.provider)
    print('Configured local runtime provider '+args.provider+' with binding '+ident)


if __name__=='__main__':main()
