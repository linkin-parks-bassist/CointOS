"""A do-nothing-clever kt for quick tests.

CointOS only needs kt to store and return Markdown leaves, so quick tests use
this file-backed stand-in for the handful of commands CointOS issues (`init`,
`open --json`, `add`, `rewrite`, `info`). Everything else succeeds with no
output. Real kt behaviour is covered by tests marked `@pytest.mark.slow`.
"""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

BRANCHES = ('how', 'what', 'where', 'why', 'does', 'is')
INLINE = re.compile(r'^!\[\[([^\]]+)\]\]$', re.M)


def _revision(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _roots(cwd, env):
    roots = {'local': Path(cwd) / '.knowledge',
             'global': Path(env.get('KT_GLOBAL_ROOT', str(Path(cwd) / 'knowledge-tools/global')))}
    config = env.get('KT_CONFIG')
    if config and Path(config).is_file():
        for name, binding in json.loads(Path(config).read_text()).get('roots', {}).items():
            roots.setdefault(name, Path(binding['path']))
    return roots


def _file(address, roots):
    scope, _, relative = address.partition(':')
    if not relative:
        scope, relative = 'local', address
    root = roots.get(scope) or (Path(scope) if scope.startswith('/') else None)
    if root is None:
        raise ValueError(f'unknown root {scope}')
    return root / relative


def _open(address, roots, seen=None):
    seen = set() if seen is None else seen
    path = _file(address, roots)
    source = path.read_text()
    inlines = []

    def expand(match):
        target = match.group(1)
        qualified = target if ':' in target else address.partition(':')[0] + ':' + target
        if qualified in seen:
            return match.group(0)
        try:
            sub = _open(qualified, roots, seen | {address})
        except OSError:
            return match.group(0)
        inlines.append({'address': qualified, 'revision': sub['revision']})
        inlines.extend(sub['inlines'])
        return f'[Begin inline: {qualified}]\n{sub["rendered"].strip()}\n[End inline: {qualified}]'

    rendered = INLINE.sub(expand, source)
    return {'address': address, 'source': source, 'rendered': rendered,
            'revision': _revision(source), 'inlines': inlines}


def _question_path(question):
    return '/'.join(word.casefold() for word in question.split()) + '.md'


def _command(arguments, cwd, env):
    roots = _roots(cwd, env)
    words = [item for item in arguments if item != '--']
    command = words[0] if words else ''
    rest = [item for item in words[1:] if not item.startswith('--')]
    if command == 'init':
        tree = roots['local']
        if tree.exists():
            return 2, '', 'kt: tree already exists\n'
        for branch in BRANCHES:
            (tree / branch).mkdir(parents=True, exist_ok=True)
        (tree / 'where/am').mkdir(parents=True, exist_ok=True)
        (tree / 'where/am/i.md').write_text((rest[0] if rest else '') + '\n')
        return 0, '', ''
    if command == 'open':
        try:
            return 0, json.dumps(_open(rest[0], roots)), ''
        except (OSError, ValueError) as error:
            return 2, '', f'kt: {error}\n'
    if command == 'add':
        question, body = rest[0], rest[1]
        if len(body.split()) > 500:
            return 2, '', f'kt: Too long ({len(body.split())} words, hard limit 500).\n'
        path = roots['local'] / _question_path(question)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        return 0, 'Created.\n', ''
    if command == 'rewrite':
        address, revision, body = rest[0], rest[1], rest[2]
        if len(body.split()) > 500:
            return 2, '', f'kt: Too long ({len(body.split())} words, hard limit 500).\n'
        path = _file(address, roots)
        if _revision(path.read_text()) != revision:
            return 4, '', 'kt: stale revision\n'
        path.write_text(body)
        return 0, _revision(body) + '\n', ''
    if command == 'info':
        sections = []
        for address in ('global:how/to/use/knowledgetrees.md', 'local:where/am/i.md'):
            try:
                sections.append(f'=== {address} ===\n' + _open(address, roots)['rendered'].strip())
            except (OSError, ValueError):
                pass
        return 0, '\n'.join(sections) + '\n', ''
    return 0, '', ''


def run(argv, cwd=None, env=None, input=None):
    code, stdout, stderr = _command([str(item) for item in argv[1:]], cwd or os.getcwd(), env or os.environ)
    return subprocess.CompletedProcess(list(argv), code, stdout, stderr)
