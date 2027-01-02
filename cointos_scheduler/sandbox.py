"""Air-gapped bwrap and rootless Podman container sandboxing for untrusted/external agents."""
import os
from pathlib import Path
import shutil

HOST_ENV_STRIP = (
    'DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS',
    'SSH_AUTH_SOCK', 'SSH_AGENT_PID', 'GPG_AGENT_INFO', 'PULSE_SERVER',
    'XDG_RUNTIME_DIR', 'SESSION_MANAGER', 'DESKTOP_SESSION',
    'COINTOS_AGENT', 'COINTOS_TASK_ID', 'COINTOS_CONFIG', 'COINTOS_STATE',
    'OPENCODE_SERVER', 'KT_CONFIG', 'KT_GLOBAL_ROOT', 'KT_ACTOR',
)

SYSTEM_RO_MOUNTS = ('/usr', '/bin', '/sbin', '/lib', '/lib64', '/etc/alternatives', '/etc/ld.so.cache', '/etc/ld.so.conf', '/etc/ld.so.conf.d')
NETWORK_RO_MOUNTS = ('/etc/resolv.conf', '/etc/hosts', '/etc/nsswitch.conf', '/etc/ssl', '/etc/ca-certificates')


def validate(spec):
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise ValueError('sandbox must be a JSON object')
    mode = spec.get('mode', 'bwrap-airgap')
    if mode not in ('bwrap-airgap', 'container'):
        raise ValueError('sandbox mode must be bwrap-airgap or container')
    network = spec.get('network', 'none')
    if network not in ('none', 'slirp4netns', 'bridge', 'host'):
        raise ValueError('sandbox network must be none, slirp4netns, bridge or host')
    if mode == 'container':
        image = spec.get('image')
        if not isinstance(image, str) or not image.strip():
            raise ValueError('container sandbox requires an image name')
    if spec.get('expose_host_home'):
        raise ValueError('sandbox cannot expose host home directory')
    allowed_tools = spec.get('allowed_tools')
    if allowed_tools is not None and (not isinstance(allowed_tools, list) or not all(isinstance(t, str) for t in allowed_tools)):
        raise ValueError('sandbox allowed_tools must be a list of tool names')
    ro_mounts = spec.get('ro_mounts') or {}
    if not isinstance(ro_mounts, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not v.startswith('/') for k, v in ro_mounts.items()):
        raise ValueError('sandbox ro_mounts must map host paths to absolute container paths')
    return {
        'mode': mode,
        'network': network,
        'image': spec.get('image'),
        'workspace': str(Path(spec['workspace']).expanduser().resolve()) if spec.get('workspace') else None,
        'readonly_workspace': bool(spec.get('readonly_workspace', False)),
        'ro_mounts': {str(Path(k).expanduser().resolve()): v for k, v in ro_mounts.items()},
        'inference_socket_dir': str(Path(spec['inference_socket_dir']).expanduser().resolve()) if spec.get('inference_socket_dir') else None,
        'hostname': str(spec.get('hostname') or 'sandbox'),
        'memory_limit': str(spec.get('memory_limit') or '2g'),
        'cpus': spec.get('cpus', 2),
        'pids_limit': int(spec.get('pids_limit', 256)),
        'allowed_tools': list(allowed_tools) if allowed_tools is not None else None,
        'allow_mcp': list(spec.get('allow_mcp') or []),
        'allowed_peers': list(spec.get('allowed_peers') or []),
        'expose_system_knowledge': bool(spec.get('expose_system_knowledge', False)),
    }


def scrubbed_env(env, sandbox_workspace='/workspace'):
    """Strip host desktop, SSH, D-Bus, user identity, and credential variables from sandboxed child env."""
    cleaned = dict(env)
    for key in HOST_ENV_STRIP:
        cleaned.pop(key, None)
    for key in ('USER', 'LOGNAME', 'USERNAME', 'HOSTNAME', 'MAIL', 'OLDPWD', 'SHLVL'):
        cleaned.pop(key, None)
    cleaned['USER'] = 'agent'
    cleaned['LOGNAME'] = 'agent'
    cleaned['HOSTNAME'] = 'sandbox'
    cleaned['HOME'] = '/tmp/sandbox-home'
    cleaned['TMPDIR'] = '/tmp'
    cleaned['PWD'] = sandbox_workspace
    return cleaned


def bwrap_airgap_command(spec, workspace, instance_dir, command, *, ro_binds=()):
    """Build a bubblewrap command that air-gaps the child from host filesystem, hostname, user info, and network."""
    bwrap = shutil.which('bwrap')
    if not bwrap:
        raise RuntimeError('bubblewrap (bwrap) is required for bwrap-airgap sandbox')
    validated = validate(spec)
    ws = str(Path(validated['workspace'] or workspace).expanduser().resolve())
    inst = str(Path(instance_dir).expanduser().resolve())

    args = [
        bwrap,
        '--die-with-parent',
        '--unshare-user',
        '--unshare-pid',
        '--unshare-ipc',
        '--unshare-uts',
        '--unshare-cgroup',
        '--hostname', validated['hostname'],
        '--cap-drop', 'ALL',
        '--new-session',
        '--proc', '/proc',
        '--dev', '/dev',
        '--tmpfs', '/tmp',
        '--tmpfs', '/var/tmp',
        '--tmpfs', '/home',
        '--dir', '/tmp/sandbox-home',
    ]
    if validated['network'] == 'none':
        args.append('--unshare-net')

    for path in SYSTEM_RO_MOUNTS:
        if Path(path).exists():
            args.extend(['--ro-bind', path, path])
    if validated['network'] != 'none':
        for path in NETWORK_RO_MOUNTS:
            if Path(path).exists():
                args.extend(['--ro-bind', path, path])
    for path in ro_binds:
        resolved = str(Path(path).expanduser().resolve())
        if Path(resolved).exists():
            args.extend(['--ro-bind', resolved, resolved])

    # Mount the workspace at neutral /workspace so host directory names (e.g. /home/david/...) are never visible!
    ws_flag = '--ro-bind' if validated['readonly_workspace'] else '--bind'
    args.extend([ws_flag, ws, '/workspace'])
    args.extend(['--bind', inst, '/state'])
    for host_path, dest_path in sorted(validated['ro_mounts'].items()):
        if Path(host_path).exists():
            args.extend(['--ro-bind', host_path, dest_path])
    if validated['inference_socket_dir'] and Path(validated['inference_socket_dir']).exists():
        args.extend(['--ro-bind', validated['inference_socket_dir'], '/run/inference'])
    args.extend(['--chdir', '/workspace', '--', *command])
    return args


def container_command(spec, workspace, instance_dir, command, *, container_name=None, env=None):
    """Build a rootless Podman command for zero-awareness container-isolated agent execution."""
    podman = shutil.which('podman')
    if not podman:
        raise RuntimeError('podman is required for container sandbox mode')
    validated = validate(spec)
    ws = str(Path(validated['workspace'] or workspace).expanduser().resolve())
    inst = str(Path(instance_dir).expanduser().resolve())
    ws_mode = 'ro,Z' if validated['readonly_workspace'] else 'rw,Z'

    args = [
        podman, 'run', '--rm', '--init',
        '--hostname', validated['hostname'],
        '--cap-drop=ALL',
        '--security-opt=no-new-privileges',
        f"--network={validated['network']}",
        f"--memory={validated['memory_limit']}",
        f"--cpus={validated['cpus']}",
        f"--pids-limit={validated['pids_limit']}",
        '--read-only',
        '--tmpfs', '/tmp:rw,noexec,nosuid,size=512m',
        '--tmpfs', '/var/tmp:rw,noexec,nosuid,size=256m',
        '-v', f'{ws}:/workspace:{ws_mode}',
        '-v', f'{inst}:/state:rw,Z',
        '-w', '/workspace',
    ]
    for host_path, dest_path in sorted(validated['ro_mounts'].items()):
        args.extend(['-v', f'{host_path}:{dest_path}:ro,Z'])
    if validated['inference_socket_dir']:
        args.extend(['-v', f"{validated['inference_socket_dir']}:/run/inference:ro,Z"])
    if container_name:
        args.extend(['--name', container_name])
    if env:
        for key, value in sorted(env.items()):
            args.extend(['-e', f'{key}={value}'])
    args.append(validated['image'])
    args.extend(command)
    return args


def peer_allowed(spec, peer_id):
    """Whether a sandboxed agent may send to or receive from peer_id."""
    validated = validate(spec)
    if not validated:
        return True
    return peer_id in set(validated['allowed_peers'])


def narrow_tools(station_tools, spec):
    """Restrict station tools to the intersection with sandbox.allowed_tools."""
    validated = validate(spec)
    if not validated or validated['allowed_tools'] is None:
        return station_tools
    allowed = set(validated['allowed_tools'])
    if station_tools is None or '*' in station_tools:
        return sorted(allowed)
    return [t for t in station_tools if t in allowed]


def narrow_mcp(servers, spec):
    """Strip host MCP servers unless explicitly listed in sandbox.allow_mcp."""
    validated = validate(spec)
    if not validated:
        return servers
    allow = set(validated['allow_mcp'])
    return {name: cfg for name, cfg in (servers or {}).items() if name in allow}
