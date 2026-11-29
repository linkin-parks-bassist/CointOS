"""Produce a portable bundle from a supported local source format."""
import argparse
import json
from pathlib import Path
from agent_events.importers.cointos import export
from agent_events.context import atomic

parser=argparse.ArgumentParser()
parser.add_argument('--source-root',type=Path,required=True)
parser.add_argument('--profile',required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
instructions=(Path(__file__).resolve().parents[1]/'templates/coordinator.md').read_text()
bundle=export(args.source_root,args.profile,instructions)
atomic(args.output.expanduser(),json.dumps(bundle,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({'identity':bundle['identity']['id'],'history_events':len(bundle['history_events']),
    'output':str(args.output),'sources_enabled':False}))
