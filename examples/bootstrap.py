"""Configure an example identity and filesystem subscription through public HTTP."""
import argparse
import json
from pathlib import Path
from cointos_scheduler.client import call

parser = argparse.ArgumentParser()
parser.add_argument('--url', default='http://127.0.0.1:4220')
parser.add_argument('--token-file', type=Path, required=True)
parser.add_argument('--directory', type=Path, required=True)
parser.add_argument('--backend', default='local')
args = parser.parse_args()
directory = args.directory.expanduser().resolve(strict=True)
token = args.token_file.expanduser().read_text().strip()
for action, body in [
    ('stations', {'id': 'desk', 'directory': str(directory), 'tools': ['read'], 'local_only': True}),
    ('streams', {'id': 'workspace'}),
    ('identities', {'id': 'watcher', 'station': 'desk', 'backend': args.backend,
        'context': 'Observe workspace events and report useful findings. Use send_message to user for reports.'}),
    ('subscriptions', {'id': 'workspace-watcher', 'stream': 'workspace', 'target': 'watcher'}),
    ('sources', {'id': 'workspace-files', 'kind': 'filesystem', 'path': str(directory), 'stream': 'workspace', 'glob': '*.txt'})
]:
    print(json.dumps(call(args.url, token, action, body)))
