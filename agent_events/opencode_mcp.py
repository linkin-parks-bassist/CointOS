"""Install the OpenCode integration and launch its shared CointOS MCP transport."""
import argparse
import json
from pathlib import Path
import sys
from . import interactive_mcp


def install_into_opencode(config_path=None):
    """Register the `cointos` MCP server and `cointos-inbox` steer plugin in OpenCode's opencode.json."""
    path = Path(config_path or (Path.home() / '.config/opencode2/opencode/opencode.json')).expanduser()
    data = json.loads(path.read_text()) if path.is_file() else {}
    mcp_section = data.setdefault('mcp', {})
    servers = mcp_section.setdefault('servers', {}) if isinstance(mcp_section.get('servers'), dict) or 'servers' in mcp_section else mcp_section
    servers['cointos'] = {
        'type': 'local',
        'command': [sys.executable, '-m', 'agent_events.opencode_mcp'],
        'disabled': False,
    }
    plugin_dir = path.parent / 'plugins/cointos-inbox'
    plugin_dir.mkdir(parents=True, exist_ok=True)
    plugin_src = Path(__file__).with_name('opencode_inbox_plugin.mjs')
    if plugin_src.is_file():
        (plugin_dir / 'index.mjs').write_bytes(plugin_src.read_bytes())
        (plugin_dir / 'package.json').write_text('{"type":"module"}\n')
    plugins = data.setdefault('plugins', [])
    if str(plugin_dir) not in plugins:
        plugins.append(str(plugin_dir))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, indent=2) + '\n')
    tmp.replace(path)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', default=None)
    parser.add_argument('--install', action='store_true')
    parser.add_argument('--config', type=Path)
    args = parser.parse_args()
    if args.install:
        print(f'Installed cointos MCP server into {install_into_opencode(args.config)}')
    else:
        interactive_mcp.main('opencode', ['--profile', args.profile] if args.profile else [])


if __name__ == '__main__':
    main()
